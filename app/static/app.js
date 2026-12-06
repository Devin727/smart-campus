/* 스마트 캠퍼스 관제 화면.
 *
 * 브라우저는 서버(REST + SSE)하고만 이야기한다. 브로커에는 붙지 않는다.
 * 방 이름 · 기기 구성은 코드에 적지 않고 /devices 응답으로 그린다.
 * 기기 ID · 방 이름 · 경보 문구는 기기가 보낸 값에서 온 것이라 믿을 수 없다.
 *   → 화면에는 항상 textContent 로만 넣는다 (innerHTML 을 쓰지 않는다).
 */
"use strict";

const API = "/api/v1";
const HISTORY_MAX = 90;                 // 기기별 그래프에 남기는 점 개수
const POLL_MS = 3000;                   // SSE 를 보완하는 주기 조회 (상태 · 최신값)
const TOKEN_KEY = "campus.token";

const KIND = {
  env: "온습도", co2: "CO2", occupancy: "재실", power: "전력", door: "출입문", vent: "환기장치", imu: "움직임",
};
const ALERT_NAME = {
  overheat: "과열", co2_high: "CO2 높음", overload: "과부하", over_capacity: "정원 초과",
  door_open_long: "문 열림 지속", fall: "낙상 감지",
};
const STATUS_NAME = { online: "정상", stale: "응답 없음", offline: "연결 끊김" };

const state = {
  token: null, role: null, meta: null,
  devices: new Map(),        // device_id → {device_id, type, room, status, last_seen}
  latest: new Map(),         // device_id → {data, received_at}
  history: new Map(),        // device_id → [숫자]
  alerts: [],                // 최신이 앞
  alertSeen: new Set(),
  alertAt: new Map(),        // device_id → 마지막 경보를 받은 시각 (화면 강조용)
  room: null,
  es: null, timers: [],
};

// ── 작은 도구 ───────────────────────────────────────────────────────────────
const $ = (id) => document.getElementById(id);

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k === "style") Object.assign(node.style, v);
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null) node.append(c);
  return node;
}

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
function timeText(ms) {
  const d = new Date(ms), two = (n) => String(n).padStart(2, "0");
  return `${two(d.getHours())}:${two(d.getMinutes())}:${two(d.getSeconds())}`;
}
const num = (v, digits = 1) => (typeof v === "number" ? (Number.isInteger(v) ? String(v) : v.toFixed(digits)) : "–");

function agoText(ms) {
  if (ms == null) return "수신 기록 없음";
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
  if (s < 2) return "방금";
  if (s < 60) return `${s}초 전`;
  if (s < 3600) return `${Math.floor(s / 60)}분 ${s % 60}초 전`;
  return `${Math.floor(s / 3600)}시간 전`;
}

// ── 값 해석 ─────────────────────────────────────────────────────────────────
/** 기기 종류별 대표값. {text, unit, sub, value(그래프용 숫자), limit(경보 기준)} */
function describe(type, data) {
  if (!data) return { text: "–", unit: "", sub: "", value: null };
  switch (type) {
    case "env": return { text: num(data.temperature), unit: "°C", sub: `습도 ${num(data.humidity)}%`, value: data.temperature, limit: 30 };
    case "co2": return { text: num(data.co2, 0), unit: "ppm", sub: "", value: data.co2, limit: 2500 };
    case "occupancy": return { text: num(data.count, 0), unit: "명", sub: `정원 ${num(data.capacity, 0)}명`, value: data.count, limit: data.capacity };
    case "power": return { text: num(data.power), unit: "W", sub: `누적 ${num(data.energy)}`, value: data.power, limit: 600 };
    case "door": return { text: data.state === "open" ? "열림" : "닫힘", unit: "", sub: "", value: data.state === "open" ? 1 : 0 };
    case "vent": return { text: data.state === "on" ? "켜짐" : "꺼짐", unit: "", sub: `소비 ${num(data.power)}W`, value: data.state === "on" ? 1 : 0 };
    case "imu": return { text: num(data.peak_g, 2), unit: "g", sub: "가속도 최댓값", value: data.peak_g, limit: 2.5 };
    default: {
      const key = Object.keys(data).find((k) => typeof data[k] === "number");
      return { text: key ? num(data[key]) : "–", unit: key || "", sub: "", value: key ? data[key] : null };
    }
  }
}

/** 지금 값이 경보 조건인가 (화면 강조용. 경보 자체는 서버가 판정한다) */
function overLimit(type, data) {
  if (!data) return false;
  if (type === "env") return data.temperature >= 30;
  if (type === "co2") return data.co2 >= 2500;
  if (type === "power") return data.power >= 600;
  if (type === "occupancy") return data.count > data.capacity;
  if (type === "imu") return data.peak_g >= 2.5;
  return false;
}

function isAlerting(dev) {
  const latest = state.latest.get(dev.device_id);
  if (dev.status === "online" && overLimit(dev.type, latest && latest.data)) return true;
  const at = state.alertAt.get(dev.device_id);
  // 문 열림 · 낙상은 값만으로 알 수 없어서, 경보를 받은 뒤 잠시 강조한다
  if (at && Date.now() - at < 30000) return true;
  if (dev.type === "door" && at && latest && latest.data.state === "open" && latest.received_at <= at) return true;
  return false;
}

function pushHistory(id, type, data) {
  const v = describe(type, data).value;
  if (typeof v !== "number") return;
  const list = state.history.get(id) || [];
  list.push(v);
  if (list.length > HISTORY_MAX) list.splice(0, list.length - HISTORY_MAX);
  state.history.set(id, list);
}

// ── 서버 호출 ───────────────────────────────────────────────────────────────
async function api(path, options = {}) {
  const res = await fetch(API + path, {
    ...options,
    headers: { ...(options.body ? { "Content-Type": "application/json" } : {}), Authorization: `Bearer ${state.token}`, ...(options.headers || {}) },
  });
  if (res.status === 401) { logout("로그인이 만료됐어요. 다시 로그인해 주세요."); throw new Error("unauthorized"); }
  return res;
}
const getJson = async (path) => (await api(path)).json();

// ── 로그인 · 로그아웃 ───────────────────────────────────────────────────────
$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("login-error").textContent = "";
  const body = { username: $("username").value.trim(), password: $("password").value };
  try {
    const res = await fetch(`${API}/auth/login`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (!res.ok) { $("login-error").textContent = res.status === 401 ? "아이디 또는 비밀번호가 맞지 않아요." : "입력을 다시 확인해 주세요."; return; }
    const json = await res.json();
    // sessionStorage: 탭을 닫으면 사라진다. localStorage 보다 남는 범위가 좁다.
    sessionStorage.setItem(TOKEN_KEY, json.access_token);
    $("password").value = "";
    start(json.access_token);
  } catch { $("login-error").textContent = "서버에 연결하지 못했어요."; }
});

$("logout").addEventListener("click", () => logout());

function logout(message) {
  sessionStorage.removeItem(TOKEN_KEY);
  if (state.es) state.es.close();
  state.timers.forEach(clearInterval);
  Object.assign(state, { token: null, role: null, meta: null, es: null, timers: [], alerts: [], room: null });
  for (const key of ["devices", "latest", "history", "alertAt"]) state[key].clear();
  state.alertSeen.clear();
  built.clear();
  $("app").hidden = true;
  $("login").hidden = false;
  $("login-error").textContent = message || "";
}

// ── 시작 ────────────────────────────────────────────────────────────────────
async function start(token) {
  state.token = token;
  try {
    state.meta = await getJson("/meta");
  } catch { return; }
  state.role = state.meta.role;
  $("login").hidden = true;
  $("app").hidden = false;
  $("meta-prefix").textContent = state.meta.topic_prefix;
  $("meta-student").textContent = state.meta.student_id || "–";
  $("meta-user").textContent = `${state.meta.username} · ${state.role === "manager" ? "환기장치 제어" : "조회 전용"}`;

  showBroker(state.meta.broker);
  await Promise.all([refreshDevices(), refreshLatest(), refreshAlerts()]);
  await loadHistory();
  connectEvents();
  state.timers = [
    setInterval(() => { refreshDevices(); refreshLatest(); refreshBroker(); }, POLL_MS),
    setInterval(render, 1000),            // 시계 · "n초 전" 갱신
  ];
  render();
}

// 앱 ↔ 브로커 연결. 끊겨 있으면 기기 값 · 상태가 그 시각 이후로 멈춘 것이므로 화면에 밝힌다.
// (출입문은 stale 판정이 없어서, 이 표시가 없으면 브로커가 죽어도 "정상"으로만 보인다)
async function refreshBroker() {
  try { showBroker((await getJson("/meta")).broker); } catch { /* 다음 주기에 다시 시도 */ }
}

function showBroker(broker) {
  if (!broker) return;
  const up = broker.connected;
  $("broker-chip").className = `chip live ${up ? "on" : "warn"}`;
  $("broker-text").textContent = up ? "브로커 연결됨" : "브로커 연결 끊김";
  $("broker-notice").hidden = up;
  if (!up) {
    $("broker-notice").textContent =
      `앱과 브로커 사이가 ${timeText(broker.since)} 부터 끊겨 있어요. 아래 값과 기기 상태는 그 뒤로 갱신되지 않았고, 환기장치 명령은 실패해요. 다시 연결을 시도하고 있어요.`;
  }
}

async function refreshDevices() {
  try {
    const list = await getJson("/devices");
    const ids = new Set(list.map((d) => d.device_id));
    for (const id of [...state.devices.keys()]) if (!ids.has(id)) state.devices.delete(id);
    for (const d of list) state.devices.set(d.device_id, d);
    schedule();
  } catch { /* 다음 주기에 다시 시도 */ }
}

async function refreshLatest() {
  try {
    for (const item of await getJson("/latest")) {
      const prev = state.latest.get(item.device_id);
      if (prev && prev.received_at >= item.received_at) continue;
      state.latest.set(item.device_id, { data: item.data, received_at: item.received_at });
      const dev = state.devices.get(item.device_id);
      if (dev && dev.type === "imu") pushHistory(item.device_id, "imu", item.data);   // imu 는 SSE 로 오지 않는다
    }
    schedule();
  } catch { /* 다음 주기에 다시 시도 */ }
}

async function refreshAlerts() {
  try {
    const { items } = await getJson("/alerts");
    for (const a of items) addAlert(a, false);
    schedule();
  } catch { /* 무시 */ }
}

/** 그래프가 빈 채로 시작하지 않도록 최근 10분 값을 /readings 로 채운다 */
async function loadHistory() {
  const from = Date.now() - 10 * 60 * 1000;
  await Promise.all([...state.devices.values()].filter((d) => d.type !== "imu").map(async (d) => {
    try {
      const { items } = await getJson(`/readings?device_id=${encodeURIComponent(d.device_id)}&from=${from}&limit=1000`);
      state.history.set(d.device_id, []);
      for (const item of items.slice(-HISTORY_MAX)) pushHistory(d.device_id, d.type, item.data);
    } catch { /* 그래프만 비어 있게 둔다 */ }
  }));
}

function addAlert(alert, fresh) {
  if (state.alertSeen.has(alert.alert_id)) return;
  state.alertSeen.add(alert.alert_id);
  alert.fresh = fresh;
  state.alerts.unshift(alert);
  state.alerts.sort((a, b) => b.started_at - a.started_at);
  if (fresh) {
    state.alertAt.set(alert.device_id, Date.now());
    toast(`${alert.room} ${ALERT_NAME[alert.type] || alert.type}`, alert.message);
  }
}

// ── 실시간 (SSE) ────────────────────────────────────────────────────────────
function connectEvents() {
  // EventSource 는 Authorization 헤더를 붙일 수 없어서 이 연결만 토큰을 쿼리로 보낸다
  const es = new EventSource(`${API}/events?token=${encodeURIComponent(state.token)}`);
  state.es = es;
  const live = (on, text) => { $("live-chip").className = `chip live ${on ? "on" : "down"}`; $("live-text").textContent = text; };
  es.onopen = () => live(true, "실시간 연결됨");
  es.onerror = () => {
    live(false, "재연결 중");
    // 끊긴 이유가 토큰 만료인지 확인한다 (만료면 api() 가 로그인 화면으로 보낸다)
    api("/meta").catch(() => {});
  };
  es.addEventListener("reading", (e) => {
    const msg = JSON.parse(e.data);
    const dev = state.devices.get(msg.device_id);
    if (!dev) { refreshDevices(); return; }
    const now = Date.now();
    state.latest.set(msg.device_id, { data: msg.data, received_at: now });
    dev.last_seen = now;
    pushHistory(msg.device_id, dev.type, msg.data);
    schedule();
  });
  es.addEventListener("status", (e) => {
    const msg = JSON.parse(e.data);
    const dev = state.devices.get(msg.device_id);
    if (dev) dev.status = msg.status; else refreshDevices();
    schedule();
  });
  es.addEventListener("alert", (e) => { addAlert(JSON.parse(e.data), true); schedule(); });
}

// ── 그리기 ──────────────────────────────────────────────────────────────────
let scheduled = false;
function schedule() {
  if (scheduled) return;
  scheduled = true;
  requestAnimationFrame(() => { scheduled = false; render(); });
}

/** 구조(기기 구성)가 바뀔 때만 DOM 을 다시 만들고, 평소에는 글자만 바꾼다. 버튼을 누르는 도중 사라지지 않게 하려는 것. */
const built = new Map();
function ensure(key, signature, build) {
  const prev = built.get(key);
  if (prev && prev.signature === signature) return prev.refs;
  const refs = build();
  built.set(key, { signature, refs });
  return refs;
}

function rooms() {
  return [...new Set([...state.devices.values()].map((d) => d.room))].sort();
}
function devicesIn(room) {
  return [...state.devices.values()].filter((d) => d.room === room).sort((a, b) => a.device_id.localeCompare(b.device_id));
}

function render() {
  if (!state.token) return;
  $("clock").textContent = timeText(Date.now());
  const all = [...state.devices.values()].sort((a, b) => a.device_id.localeCompare(b.device_id));
  const roomList = rooms();
  if (!state.room || !roomList.includes(state.room)) state.room = roomList[0] || null;

  renderSummary(all);
  renderTabs(roomList);
  renderScene();
  renderDeviceList();
  renderRooms(roomList);
  renderAlerts();
  renderTable(all);
}

function renderSummary(all) {
  const count = (s) => all.filter((d) => d.status === s).length;
  $("sum-online").textContent = count("online");
  $("sum-total").textContent = `/ ${all.length}`;
  $("sum-stale").textContent = count("stale");
  $("sum-stale").classList.toggle("has", count("stale") > 0);
  $("sum-offline").textContent = count("offline");
  $("sum-offline").classList.toggle("has", count("offline") > 0);
  $("sum-alerts").textContent = state.alerts.length;
  const last = state.alerts[0];
  $("sum-alert-last").textContent = last ? `마지막 ${timeText(last.started_at)} · ${ALERT_NAME[last.type] || last.type}` : "아직 없어요";
  $("devices-sub").textContent = `${all.length}대 · ${timeText(Date.now())} 기준`;
}

function roomLevel(room) {
  const list = devicesIn(room);
  if (list.some(isAlerting)) return "danger";
  if (list.some((d) => d.status === "offline")) return "off";
  if (list.some((d) => d.status === "stale")) return "warn";
  return "ok";
}

function selectRoom(room) { state.room = room; render(); }

function renderTabs(roomList) {
  const refs = ensure("tabs", roomList.join("|"), () => {
    const map = new Map();
    $("room-tabs").replaceChildren(...roomList.map((room) => {
      const dot = el("i", { class: "dot" });
      const btn = el("button", { type: "button", role: "tab", onclick: () => selectRoom(room) }, dot, el("span", { text: room }));
      map.set(room, { btn, dot });
      return btn;
    }));
    return map;
  });
  for (const [room, { btn, dot }] of refs) {
    btn.setAttribute("aria-selected", String(room === state.room));
    dot.className = `dot ${roomLevel(room)}`;
  }
}

// ── 3D 강의실 ───────────────────────────────────────────────────────────────
const ROOM_W = 520, ROOM_D = 400, WALL_H = 190;

/** 직육면체. (x, y) 는 바닥에서의 위치, z 는 바닥에서 띄운 높이 */
function box(cls, x, y, z, w, d, h) {
  const px = (v) => `${v}px`;
  const face = (c, style) => el("div", { class: `face ${c}`, style });
  return el("div", { class: `box ${cls}`, style: { left: px(x), top: px(y), width: px(w), height: px(d), transform: `translateZ(${z}px)` } },
    face("f up", { left: 0, top: px(-h), width: px(w), height: px(h) }),                       // 뒤
    face("s", { left: px(-h), top: 0, width: px(h), height: px(d), transformOrigin: "100% 50%", transform: "rotateY(90deg)" }),      // 왼쪽
    face("s", { left: px(w - h), top: 0, width: px(h), height: px(d), transformOrigin: "100% 50%", transform: "rotateY(90deg)" }),  // 오른쪽
    face("f up", { left: 0, top: px(d - h), width: px(w), height: px(h) }),                    // 앞
    face("top", { left: 0, top: 0, width: px(w), height: px(d), transform: `translateZ(${h}px)` }),
  );
}

function label(x, y, z) {
  const main = el("span");
  const small = el("small");
  const node = el("div", { class: "label", style: { left: `${x}px`, top: `${y}px`, "--z": `${z}px` } }, main, small);
  node.style.setProperty("--z", `${z}px`);
  return { node, main, small };
}

const DESKS = [];
for (const y of [130, 215, 300]) for (const x of [110, 210, 310, 410]) DESKS.push({ x, y });
const SEATS = DESKS.flatMap((d) => [{ x: d.x + 12, y: d.y + 40 }, { x: d.x + 48, y: d.y + 40 }]);

/** 종류별 기기 자리. n 은 같은 종류 안에서의 순번 */
function place(type, n) {
  switch (type) {
    case "env": return { x: 50 + n * 44, y: 0, z: 104, wall: "back" };
    case "vent": return { x: 392 - n * 90, y: 0, z: 118, wall: "back" };
    case "co2": return { x: 0, y: 96 + n * 44, z: 104, wall: "left" };
    case "occupancy": return { x: 0, y: 236 - n * 44, z: 150, wall: "left" };
    case "door": return { x: 0, y: 300 - n * 90, z: 0, wall: "left" };
    case "power": return { x: 452, y: 34 + n * 56, z: 0 };
    case "imu": { const d = DESKS[n % DESKS.length]; return { x: d.x + 30, y: d.y + 10, z: 30 }; }
    default: return { x: 470, y: 330 - n * 34, z: 0 };
  }
}

function buildScene(list) {
  const world = $("world");
  const refs = { devices: new Map(), people: [], heat: null, haze: null, board: null };
  const nodes = [];
  nodes.push(el("div", { class: "floor" }));
  refs.heat = el("div", { class: "heat", style: { transform: "translateZ(1px)" } });
  refs.haze = el("div", { class: "haze", style: { transform: "translateZ(70px)" } });
  nodes.push(refs.heat);
  nodes.push(el("div", { class: "wall up", style: { left: 0, top: `${-WALL_H}px`, width: `${ROOM_W}px`, height: `${WALL_H}px` } }));
  nodes.push(el("div", { class: "wall side", style: { left: `${-WALL_H}px`, top: 0, width: `${WALL_H}px`, height: `${ROOM_D}px`, transformOrigin: "100% 50%", transform: "rotateY(90deg)" } }));
  refs.board = el("strong", { class: "board-room" });
  nodes.push(el("div", { class: "board", style: { left: "115px", top: "-116px", width: "260px", height: "118px", transformOrigin: "50% 100%", transform: "translateZ(48px) rotateX(-90deg)" } },
    refs.board, el("span", { class: "board-dept", text: "Department of Embedded System Engineering" })));
  nodes.push(box("desk", 215, 60, 0, 90, 30, 34));                                  // 교탁
  for (const d of DESKS) nodes.push(box("desk", d.x, d.y, 0, 76, 34, 30));
  for (const s of SEATS) {
    const person = box("person", s.x, s.y, 0, 14, 14, 30);
    person.append(el("div", { class: "head", style: { transform: "translateZ(31px)" } }));
    person.style.visibility = "hidden";
    refs.people.push(person);
    nodes.push(person);
  }

  const order = {};
  for (const dev of list) {
    const n = order[dev.type] = (order[dev.type] ?? -1) + 1;
    const p = place(dev.type, n);
    const ref = { parts: [], extra: {} };
    let lx = p.x, ly = p.y, lz = p.z + 34;
    if (dev.type === "door") {
      nodes.push(el("div", { style: { left: "1px", top: `${p.y}px`, transform: "rotateZ(90deg)" } },
        el("div", { class: "door-frame up", style: { left: 0, top: "-112px", width: "62px", height: "112px" } })));
      const panel = el("div", { class: "door-panel up", style: { left: 0, top: "-110px", width: "60px", height: "110px" } });
      ref.extra.swing = el("div", { class: "door", style: { left: "2px", top: `${p.y}px`, transform: "rotateZ(90deg)" } }, panel);
      ref.parts.push(panel);
      nodes.push(ref.extra.swing);
      lx = 56; ly = p.y + 30; lz = 128;
    } else if (dev.type === "vent") {
      const body = box("vent-body", p.x, 0, p.z, 70, 14, 46);
      ref.extra.fan = el("div", { class: "fan", style: { left: 0, top: 0, width: "34px", height: "34px" } });
      nodes.push(body, el("div", { style: { left: `${p.x + 18}px`, top: `${15 - 34}px`, width: "34px", height: "34px", transformOrigin: "50% 100%", transform: `translateZ(${p.z + 6}px) rotateX(-90deg)` } }, ref.extra.fan));
      ref.parts.push(body);
      lx = p.x + 35; ly = 26; lz = p.z + 60;
    } else if (dev.type === "power") {
      const cab = box("cabinet", p.x, p.y, 0, 46, 40, 92);
      ref.extra.cabinet = cab;
      ref.parts.push(cab); nodes.push(cab);
      lx = p.x + 23; ly = p.y + 20; lz = 112;
    } else if (dev.type === "imu") {
      const tag = box("tag", p.x, p.y, p.z, 14, 14, 7);
      ref.extra.tag = tag;
      ref.parts.push(tag); nodes.push(tag);
      lx = p.x + 7; ly = p.y + 7; lz = p.z + 26;
    } else {
      const s = p.wall === "left" ? box("sensor", 0, p.y, p.z, 8, 22, 22) : p.wall === "back" ? box("sensor", p.x, 0, p.z, 22, 8, 22) : box("sensor", p.x, p.y, 0, 20, 20, 40);
      ref.parts.push(s); nodes.push(s);
      lx = p.wall === "left" ? 46 : p.x + 11; ly = p.wall === "back" ? 24 : p.y + 11; lz = p.z + (p.wall ? 40 : 60);
    }
    ref.label = label(lx, ly, lz);
    nodes.push(ref.label.node);
    refs.devices.set(dev.device_id, ref);
  }
  nodes.push(refs.haze);
  world.replaceChildren(...nodes);
  return refs;
}

function renderScene() {
  const room = state.room;
  const list = room ? devicesIn(room) : [];
  $("room-title").textContent = room ? `강의실 ${room}` : "강의실";
  const refs = ensure("scene", `${room}#${list.map((d) => `${d.device_id}:${d.type}`).join("|")}`, () => buildScene(list));
  refs.board.textContent = room || "";

  let maxTemp = null, maxCo2 = null, people = null, summary = [];
  for (const dev of list) {
    const ref = refs.devices.get(dev.device_id);
    const latest = state.latest.get(dev.device_id);
    const data = latest && latest.data;
    const info = describe(dev.type, data);
    const alerting = isAlerting(dev);
    const live = dev.status === "online";

    ref.label.node.className = `label ${alerting ? "alert" : dev.status}`;
    ref.label.main.textContent = live ? `${info.text}${info.unit}` : STATUS_NAME[dev.status];
    ref.label.small.textContent = dev.device_id;
    for (const part of ref.parts) part.classList.toggle("offline-obj", dev.status === "offline");

    if (!data) continue;
    if (dev.type === "env" && live) maxTemp = Math.max(maxTemp ?? -99, data.temperature);
    if (dev.type === "co2" && live) maxCo2 = Math.max(maxCo2 ?? 0, data.co2);
    if (dev.type === "occupancy") people = people || data;
    if (dev.type === "door") ref.extra.swing.style.transform = `rotateZ(${data.state === "open" ? 18 : 90}deg)`;
    if (dev.type === "vent") ref.extra.fan.classList.toggle("on", data.state === "on" && dev.status !== "offline");
    if (dev.type === "power") ref.extra.cabinet.classList.toggle("hot", alerting);
    if (dev.type === "imu") ref.extra.tag.classList.toggle("fall", alerting);
  }

  refs.heat.style.opacity = maxTemp == null ? 0 : clamp((maxTemp - 27) / 6, 0, 1) * 0.9;
  refs.haze.style.opacity = maxCo2 == null ? 0 : clamp((maxCo2 - 1200) / 2300, 0, 1) * 0.9;

  // 재실 인원: 정원 대비 비율만큼 자리를 채운다
  const filled = people && people.capacity > 0 ? Math.round(refs.people.length * clamp(people.count / people.capacity, 0, 1)) : 0;
  const over = people ? people.count > people.capacity : false;
  refs.people.forEach((p, i) => { p.style.visibility = i < filled ? "visible" : "hidden"; p.classList.toggle("over", over); });

  if (people) summary.push(`재실 ${people.count}/${people.capacity}명`);
  if (maxTemp != null) summary.push(`${num(maxTemp)}°C`);
  if (maxCo2 != null) summary.push(`CO2 ${num(maxCo2, 0)}ppm`);
  $("room-sub").textContent = list.length ? `기기 ${list.length}대 · ${summary.join(" · ") || "값을 기다리는 중"}` : "기기가 없어요";
}

// 드래그로 돌려 보기
(function enableDrag() {
  const scene = $("scene"), world = $("world");
  let rz = 38, rx = 58, start = null;
  scene.addEventListener("pointerdown", (e) => { start = { x: e.clientX, y: e.clientY, rz, rx }; scene.setPointerCapture(e.pointerId); });
  scene.addEventListener("pointermove", (e) => {
    if (!start) return;
    rz = clamp(start.rz - (e.clientX - start.x) * 0.3, 8, 80);
    rx = clamp(start.rx - (e.clientY - start.y) * 0.25, 35, 72);
    world.style.setProperty("--rz", `${rz}deg`);
    world.style.setProperty("--rx", `${rx}deg`);
  });
  const end = () => { start = null; };
  scene.addEventListener("pointerup", end);
  scene.addEventListener("pointercancel", end);
})();

// ── 선택한 방의 기기 ────────────────────────────────────────────────────────
const SVG = "http://www.w3.org/2000/svg";
function svg(tag, attrs) {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs || {})) node.setAttribute(k, v);
  return node;
}

function sparkline() {
  const root = svg("svg", { class: "spark", viewBox: "0 0 120 44", "aria-hidden": "true" });
  const area = svg("path", { class: "area" }), line = svg("path", {}), limit = svg("path", { class: "limit" });
  root.append(area, limit, line);
  return { root, area, line, limit };
}

function drawSpark(s, values, limit) {
  if (!values || values.length < 2) { s.line.setAttribute("d", ""); s.area.setAttribute("d", ""); s.limit.setAttribute("d", ""); return; }
  const showLimit = typeof limit === "number" && Math.max(...values) >= limit * 0.8;
  let lo = Math.min(...values), hi = Math.max(...values);
  if (showLimit) hi = Math.max(hi, limit);
  if (hi - lo < 1e-9) { hi += 1; lo -= 1; }
  const X = (i) => 2 + (116 * i) / (values.length - 1);
  const Y = (v) => 40 - (36 * (v - lo)) / (hi - lo);
  const d = values.map((v, i) => `${i ? "L" : "M"}${X(i).toFixed(1)} ${Y(v).toFixed(1)}`).join(" ");
  s.line.setAttribute("d", d);
  s.area.setAttribute("d", `${d} L118 44 L2 44 Z`);
  s.limit.setAttribute("d", showLimit ? `M2 ${Y(limit).toFixed(1)} L118 ${Y(limit).toFixed(1)}` : "");
}

function renderDeviceList() {
  const list = state.room ? devicesIn(state.room) : [];
  const refs = ensure("devices", `${state.role}#${state.room}#${list.map((d) => `${d.device_id}:${d.type}`).join("|")}`, () => {
    const map = new Map();
    $("device-list").replaceChildren(...list.map((dev) => {
      const r = {
        badge: el("span", { class: "badge" }), value: el("span"), unit: el("small"),
        valueBox: null, meta: el("div", { class: "device-meta" }), spark: sparkline(), row: null,
      };
      r.valueBox = el("div", { class: "device-value" }, r.value, r.unit);
      const main = el("div", {},
        el("div", { class: "device-top" }, el("span", { class: "device-name", text: dev.device_id }), el("span", { class: "device-kind", text: KIND[dev.type] || dev.type }), r.badge),
        r.valueBox, r.meta);
      r.row = el("div", { class: "device" }, main, r.spark.root);
      if (dev.type === "vent") r.row.append(ventControl(dev, r));
      map.set(dev.device_id, r);
      return r.row;
    }));
    if (!list.length) $("device-list").replaceChildren(el("p", { class: "empty", text: "이 방에는 기기가 없어요" }));
    return map;
  });

  for (const dev of list) {
    const r = refs.get(dev.device_id);
    const latest = state.latest.get(dev.device_id);
    const info = describe(dev.type, latest && latest.data);
    const alerting = isAlerting(dev);
    r.row.className = `device ${dev.status}`;
    r.badge.className = `badge ${alerting ? "alert" : dev.status}`;
    r.badge.textContent = alerting ? "경보" : STATUS_NAME[dev.status] || dev.status;
    r.value.textContent = info.text;
    r.unit.textContent = info.unit;
    r.valueBox.classList.toggle("alerting", alerting);
    const seen = dev.last_seen;
    r.meta.textContent = [info.sub, seen ? `${timeText(seen)} 수신 · ${agoText(seen)}` : "수신 기록 없음"].filter(Boolean).join(" · ");
    drawSpark(r.spark, state.history.get(dev.device_id), info.limit);
    if (r.on) {
      const stateNow = latest && latest.data.state;
      r.on.className = `btn ${stateNow === "on" ? "btn-gray" : "btn-primary"}`;
      r.off.className = `btn ${stateNow === "off" ? "btn-gray" : "btn-primary"}`;
    }
  }
}

/** 환기장치 제어. manager 에게만 버튼을 보여 준다 (서버도 viewer 의 요청을 403 으로 거부한다) */
function ventControl(dev, r) {
  if (state.role !== "manager") {
    return el("div", { class: "control" }, el("span", { class: "control-note", text: "조회 전용 계정이라 제어할 수 없어요 (manager 로 로그인하면 버튼이 보여요)" }));
  }
  r.result = el("span", { class: "control-result" });
  const send = async (action) => {
    r.on.disabled = r.off.disabled = true;
    r.result.className = "control-result";
    r.result.textContent = "명령을 보내고 응답을 기다리는 중…";
    const started = performance.now();
    try {
      // 요청마다 고유한 키. 같은 키로 다시 보내면 서버가 명령을 재발행하지 않고 같은 응답을 준다.
      const key = crypto.randomUUID ? crypto.randomUUID() : `k-${Date.now()}-${Math.random().toString(16).slice(2)}`;
      const res = await api(`/devices/${encodeURIComponent(dev.device_id)}/commands`, { method: "POST", body: JSON.stringify({ action }), headers: { "Idempotency-Key": key } });
      const sec = ((performance.now() - started) / 1000).toFixed(1);
      if (!res.ok) { r.result.className = "control-result fail"; r.result.textContent = `거부됨 (HTTP ${res.status})`; return; }
      const json = await res.json();
      const ok = json.result !== "failed";
      r.result.className = `control-result ${ok ? "ok" : "fail"}`;
      const how = { acked: "기기 응답(ack) 확인", state_confirmed: "ack 없이 상태로 확인", failed: "응답 없음 — 실패" }[json.result] || json.result;
      r.result.textContent = `${action === "on" ? "켜기" : "끄기"} · ${how} · ${sec}초 · ${json.cmd_id}`;
      refreshLatest();
    } catch { r.result.className = "control-result fail"; r.result.textContent = "요청을 보내지 못했어요"; }
    finally { r.on.disabled = r.off.disabled = false; }
  };
  r.on = el("button", { class: "btn btn-primary", type: "button", text: "켜기", onclick: () => send("on") });
  r.off = el("button", { class: "btn btn-gray", type: "button", text: "끄기", onclick: () => send("off") });
  return el("div", { class: "control" }, r.on, r.off, r.result);
}

// ── 방별 최신값 ─────────────────────────────────────────────────────────────
function renderRooms(roomList) {
  const signature = roomList.map((room) => `${room}:${devicesIn(room).map((d) => d.device_id + d.type).join(",")}`).join("|");
  const refs = ensure("rooms", signature, () => {
    const map = new Map();
    $("rooms").replaceChildren(...roomList.map((room) => {
      const r = { badge: el("span", { class: "badge" }), values: new Map(), btn: null };
      const counts = {};
      const list = devicesIn(room);
      list.forEach((d) => { counts[d.type] = (counts[d.type] || 0) + 1; });
      const cells = list.map((d) => {
        const b = el("b");
        r.values.set(d.device_id, b);
        const name = (KIND[d.type] || d.type) + (counts[d.type] > 1 ? ` ${d.device_id.split("-").pop()}` : "");
        return el("div", { class: "kv" }, el("span", { text: name }), b);
      });
      r.btn = el("button", { class: "room", type: "button", onclick: () => { selectRoom(room); window.scrollTo({ top: 0, behavior: "smooth" }); } },
        el("div", { class: "room-head" }, el("span", { class: "room-name", text: room }), r.badge),
        el("div", { class: "room-values" }, cells));
      map.set(room, r);
      return r.btn;
    }));
    return map;
  });

  for (const [room, r] of refs) {
    const list = devicesIn(room);
    const level = roomLevel(room);
    r.btn.setAttribute("aria-pressed", String(room === state.room));
    r.badge.className = `badge ${{ danger: "alert", off: "offline", warn: "stale", ok: "online" }[level]}`;
    r.badge.textContent = { danger: "경보", off: "연결 끊김 있음", warn: "응답 없음 있음", ok: `정상 ${list.length}대` }[level];
    for (const dev of list) {
      const b = r.values.get(dev.device_id);
      const latest = state.latest.get(dev.device_id);
      const info = describe(dev.type, latest && latest.data);
      b.textContent = dev.status === "online" ? `${info.text}${info.unit}` : STATUS_NAME[dev.status];
      b.className = isAlerting(dev) ? "alerting" : dev.status === "online" ? "" : "muted";
    }
  }
}

// ── 경보 · 전체 기기 ────────────────────────────────────────────────────────
function renderAlerts() {
  const shown = state.alerts.slice(0, 50);
  const refs = ensure("alerts", shown.map((a) => a.alert_id).join("|"), () => {
    const list = shown.map((a) => {
      const ago = el("span");
      const item = el("li", { class: `alert-item${a.fresh ? " fresh" : ""}` },
        el("div", { class: "alert-icon", text: "!" }),
        el("div", {},
          el("div", { class: "alert-title", text: `${ALERT_NAME[a.type] || a.type} · ${a.room}` }),
          el("div", { class: "alert-desc", text: `${a.device_id} · ${a.message} · ${a.alert_id}` })),
        el("div", { class: "alert-time" }, el("b", { text: timeText(a.started_at) }), ago));
      a.fresh = false;
      return { item, ago, at: a.started_at };
    });
    $("alerts").replaceChildren(...list.map((x) => x.item));
    return list;
  });
  for (const x of refs) x.ago.textContent = agoText(x.at);
  $("alerts-empty").hidden = shown.length > 0;
}

function renderTable(all) {
  const refs = ensure("table", all.map((d) => `${d.device_id}:${d.type}:${d.room}`).join("|"), () => {
    const map = new Map();
    $("device-table").replaceChildren(...all.map((d) => {
      const badge = el("span", { class: "badge" }), seen = el("td");
      map.set(d.device_id, { badge, seen });
      return el("tr", {}, el("td", { text: d.device_id }), el("td", { text: KIND[d.type] || d.type }), el("td", { text: d.room }), el("td", {}, badge), seen);
    }));
    return map;
  });
  for (const d of all) {
    const r = refs.get(d.device_id);
    r.badge.className = `badge ${d.status}`;
    r.badge.textContent = `${STATUS_NAME[d.status] || d.status} (${d.status})`;
    r.seen.textContent = d.last_seen ? `${timeText(d.last_seen)} · ${agoText(d.last_seen)}` : "–";
  }
}

function toast(title, text) {
  const node = el("div", { class: "toast" }, el("b", { text: "경보" }), el("span", { text: `${title} — ${text}` }));
  $("toasts").append(node);
  setTimeout(() => node.remove(), 6000);
}

// ── 진입 ────────────────────────────────────────────────────────────────────
const saved = sessionStorage.getItem(TOKEN_KEY);
if (saved) start(saved); else $("login").hidden = false;
