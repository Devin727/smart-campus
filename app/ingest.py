"""수집 파이프라인: MQTT 구독 → 검증 → 중복 제거 → SQLite 저장.

    MQTT 스레드(paho)                     이벤트 루프(asyncio)              작업 스레드
    on_message ──call_soon_threadsafe──▶ queue ──▶ consume() ──to_thread──▶ db.save_batch
    (받은 시각만 찍고 바로 넘긴다)                  (검증 · 묶기)               (트랜잭션 1개)

paho 콜백은 별도 스레드에서 실행된다. asyncio 큐는 스레드에 안전하지 않으므로
직접 넣지 않고 loop.call_soon_threadsafe 로 이벤트 루프에 넘긴다.
"""
import asyncio
import json
import logging
import secrets
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass

import paho.mqtt.client as mqtt

import config
import db
from alerts import AlertEngine, Episode, peak_g
from commands import Commands
from sse import Hub
from status import device_status
from validation import Invalid, parse_reading

log = logging.getLogger("ingest")

BATCH_MAX = 500          # 한 트랜잭션에 묶는 최대 메시지 수 (폭주 때 커밋 횟수를 줄인다)
STATS_EVERY_S = 30       # 통계 로그 주기
TICK_S = 1               # 시간이 흘러야 알 수 있는 것(stale · 문 열림 120초)을 확인하는 주기
SSE_SKIP_KINDS = ("imu",)   # 초당 여러 건 · 큰 payload 라 실시간 화면에는 보내지 않는다 (조회는 /readings)


@dataclass
class Device:
    device_id: str
    type: str
    room: str
    conn: str | None = None       # 마지막 …/status 메시지: "online" · "offline" · 아직 못 받음(None)
    conn_at: int | None = None    # 그 status 메시지를 받은 시각 (서버 기준 epoch ms)
    last_seen: int | None = None  # 마지막 데이터 수신 시각 (서버 기준 epoch ms)
    state: str | None = None      # vent 전용: 데이터 토픽으로 확인한 마지막 on/off
    state_at: int | None = None   # 그 데이터를 받은 시각
    last_cmd: str | None = None   # vent 전용: 기기가 마지막으로 적용했다고 알린 cmd_id
    latest: dict | None = None    # 화면용 최신값 (seq · ts · received_at · data). imu 는 요약만 둔다
    shown: str | None = None      # SSE 로 마지막에 알린 상태 (바뀔 때만 다시 알린다)


class Ingest:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.devices: dict[str, Device] = {}
        self.stats: Counter = Counter()
        self.queue: asyncio.Queue = asyncio.Queue()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.client: mqtt.Client | None = None
        self.tasks: list[asyncio.Task] = []
        self.prefix_depth = len(config.TOPIC_PREFIX.split("/"))
        self.hub = Hub()
        self.engine = AlertEngine()
        # 쓰기 연결은 하나다. 수집과 주기 작업이 동시에 트랜잭션을 열지 않도록 차례를 세운다.
        self.db_lock = asyncio.Lock()
        self.commands = Commands(self)
        # 앱 ↔ 브로커 연결 상태 (화면 표시용). 기기 상태 판정에는 쓰지 않는다 — 기기 상태는 계약 3절의 규칙만 따른다.
        self.broker_up = False
        self.pending_devices: dict[str, tuple] = {}     # 아직 DB 에 못 쓴 기기 행 (device_id → 행)
        self.broker_since = int(time.time() * 1000)

    async def db_call(self, fn, *args):
        """쓰기 연결을 쓰는 DB 함수를 작업 스레드에서 차례대로 실행한다."""
        async with self.db_lock:
            return await asyncio.to_thread(fn, self.conn, *args)

    # ── 시작 · 종료 ──────────────────────────────────────────────────────────
    async def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        for row in db.load_devices(self.conn):
            self.devices[row["device_id"]] = Device(row["device_id"], row["type"], row["room"],
                                                    last_seen=row["last_seen"])
        for row in db.load_latest(self.conn):
            device = self.devices.get(row["device_id"])
            if device is None:
                continue
            data = json.loads(row["data"])
            if device.type == "imu":
                data = {"peak_g": round(peak_g(data), 2)}
            device.latest = {"device_id": device.device_id, "seq": row["seq"], "ts": row["ts"],
                             "received_at": row["received_at"], "data": data}
        for row in db.load_episodes(self.conn):
            self.engine.episodes[row["device_id"]] = Episode(bool(row["active"]), row["last_end"], row["open_since"])
        # client_id 는 브로커 안에서 유일해야 한다. 같은 ID 로 두 번 붙으면 먼저 붙은 쪽이 끊긴다.
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                             client_id=f"bridge-{secrets.token_hex(4)}")
        client.username_pw_set(config.MQTT_USER, config.MQTT_PW)
        client.on_connect = self.on_connect
        client.on_disconnect = self.on_disconnect
        client.on_subscribe = self.on_subscribe
        client.on_message = self.on_message
        client.reconnect_delay_set(min_delay=1, max_delay=30)
        # connect_async: 브로커가 아직 안 떠 있어도 앱은 시작하고, 네트워크 스레드가 계속 재시도한다
        client.connect_async(config.MQTT_HOST, config.MQTT_PORT, keepalive=30)
        client.loop_start()
        self.client = client
        self.tasks = [asyncio.create_task(self.consume()), asyncio.create_task(self.report()),
                      asyncio.create_task(self.tick())]

    async def stop(self) -> None:
        if self.client:
            self.client.disconnect()
            self.client.loop_stop()
        for task in self.tasks:
            task.cancel()
        self.hub.close()

    # ── MQTT 스레드에서 실행되는 콜백 ────────────────────────────────────────
    def on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            log.error("브로커 접속 거부: %s (계정 · 비밀번호 확인)", reason_code)
            return
        log.info("브로커 접속: %s:%s", config.MQTT_HOST, config.MQTT_PORT)
        self.set_broker(True)
        # 구독은 반드시 여기서 한다. 브로커가 재시작돼 다시 붙었을 때 자동으로 재구독된다.
        # 실제 QoS = min(발행 QoS, 구독 QoS) 이므로 1 로 구독해야 door · vent · status 가 QoS 1 로 온다.
        client.subscribe(f"{config.TOPIC_PREFIX}/#", qos=1)

    def on_subscribe(self, client, userdata, mid, reason_codes, properties):
        # ACL 에 막힌 구독은 예외 없이 조용히 실패하므로 SUBACK 결과를 직접 확인한다
        for code in reason_codes:
            if code.is_failure:
                log.error("구독 거부: %s (브로커 ACL 확인)", code)
            else:
                log.info("구독 완료: %s/# (%s)", config.TOPIC_PREFIX, code)

    def on_disconnect(self, client, userdata, flags, reason_code, properties):
        log.warning("브로커 연결 끊김: %s — 자동 재접속 시도", reason_code)
        self.set_broker(False)

    def set_broker(self, up: bool) -> None:
        """paho 스레드에서 불린다. 값 두 개를 바꿀 뿐이라 잠금 없이 둔다 (읽는 쪽은 화면 표시뿐)."""
        if up != self.broker_up:
            self.broker_since = int(time.time() * 1000)
        self.broker_up = up

    def on_message(self, client, userdata, msg):
        # 판정 기준 시각은 기기의 ts 가 아니라 서버가 받은 시각이다. 가능한 한 일찍 찍는다.
        received_at = int(time.time() * 1000)
        self.loop.call_soon_threadsafe(self.queue.put_nowait, (msg.topic, msg.payload, received_at, msg.retain))

    # ── 이벤트 루프에서 실행 ─────────────────────────────────────────────────
    async def consume(self) -> None:
        while True:
            batch = [await self.queue.get()]
            while len(batch) < BATCH_MAX and not self.queue.empty():
                batch.append(self.queue.get_nowait())
            try:
                await self.handle_batch(batch)
            except Exception:
                # 한 묶음이 실패해도 수집은 계속돼야 한다
                log.exception("묶음 처리 실패 (%d건)", len(batch))
                if len(batch) > 1:
                    await self.salvage(batch)

    async def salvage(self, batch: list[tuple]) -> None:
        """실패한 묶음을 한 건씩 다시 처리한다. 문제 메시지 하나 때문에 나머지를 잃지 않기 위해서다.

        저장은 묶음마다 트랜잭션 하나라서, 실패한 첫 시도에서 들어간 행은 없다 (통계의 received 만 두 번 세어진다).
        """
        for item in batch:
            try:
                await self.handle_batch([item])
            except Exception:
                self.stats["invalid"] += 1
                self.stats["invalid:unprocessable"] += 1
                log.exception("메시지 1건을 버림: %s", item[0])

    async def handle_batch(self, batch: list[tuple]) -> None:
        # 저장에 성공할 때까지 들고 있는다. 묶음이 실패해도 새 기기 등록이 사라지지 않게 하기 위해서다.
        device_rows = self.pending_devices
        reading_rows: list[tuple] = []
        accepted: list[tuple] = []          # (Device, msg, received_at) — reading_rows 와 같은 순서
        for topic, payload, received_at, *flags in batch:
            retained = bool(flags and flags[0])           # 브로커가 보관해 둔 메시지를 구독 직후에 받은 것
            self.stats["received"] += 1
            parts = topic.split("/")[self.prefix_depth:]      # [방, 종류, 기기] + 꼬리
            if len(parts) == 4 and parts[3] == "status":
                self.handle_status(parts, payload, received_at, device_rows, retained)
            elif len(parts) == 3:
                room, kind, device_id = parts
                try:
                    msg = parse_reading(kind, payload)
                except Invalid as e:
                    self.stats["invalid"] += 1
                    self.stats[f"invalid:{e.args[0]}"] += 1
                    continue
                device = self.touch_device(device_id, kind, room, device_rows)
                reading_rows.append((device_id, int(msg["seq"]), int(msg["ts"]), received_at,
                                     json.dumps(msg["data"], ensure_ascii=False, separators=(",", ":"))))
                accepted.append((device, msg, received_at))
            elif len(parts) == 4 and parts[3] == "ack":
                self.stats["ack"] += 1
                self.commands.on_ack(payload)
            else:
                self.stats["other_topic"] += 1                 # 내가 보낸 cmd 가 되돌아온 것 등
        if not device_rows and not reading_rows:
            return
        # sqlite3 는 블로킹이다. 이벤트 루프에서 직접 부르면 그동안 HTTP · SSE 가 전부 멈춘다.
        async with self.db_lock:
            inserted = await asyncio.to_thread(db.save_batch, self.conn, list(device_rows.values()), reading_rows)
            device_rows.clear()
        new_alerts = []
        for (device, msg, received_at), row, is_new in zip(accepted, reading_rows, inserted):
            # 중복이어도 기기가 살아 있다는 증거이므로 수신 시각은 갱신한다
            device.last_seen = max(device.last_seen or 0, received_at)
            self.stats["stored" if is_new else "duplicate"] += 1
            if device.type == "vent" and received_at >= (device.state_at or 0):
                device.state, device.state_at = msg["data"].get("state"), received_at
                device.last_cmd = msg["data"].get("last_cmd")
            if not is_new:
                continue          # 중복은 경보 · SSE 에 다시 쓰지 않는다
            if received_at >= (device.latest or {}).get("received_at", 0):
                data = msg["data"] if device.type != "imu" else {"peak_g": round(peak_g(msg["data"]), 2)}
                device.latest = {"device_id": device.device_id, "seq": row[1], "ts": row[2],
                                 "received_at": received_at, "data": data}
            if device.type not in SSE_SKIP_KINDS:
                # data 는 저장한 JSON 문자열(row[4])을 그대로 이어 붙인다
                self.hub.publish("reading", f'{{"device_id":{json.dumps(device.device_id)},"seq":{row[1]},'
                                            f'"ts":{row[2]},"data":{row[4]}}}')
            alert = self.engine.on_reading(device.device_id, device.type, device.room, msg["data"], received_at)
            if alert:
                new_alerts.append(alert)
        await self.flush_alerts(new_alerts)
        self.publish_status_changes()

    async def flush_alerts(self, new_alerts: list[dict]) -> None:
        """새 경보와 바뀐 구간 상태를 저장하고, 저장된 경보를 SSE 로 알린다."""
        episode_rows = self.engine.take_dirty()
        if not new_alerts and not episode_rows:
            return
        created_at = int(time.time() * 1000)
        async with self.db_lock:
            items = await asyncio.to_thread(db.save_alerts, self.conn, new_alerts, episode_rows, created_at)
        for item in items:
            self.stats["alerts"] += 1
            log.info("경보 %s %s %s — %s", item["alert_id"], item["type"], item["device_id"], item["message"])
            self.hub.publish("alert", item)

    def publish_status_changes(self) -> None:
        now = int(time.time() * 1000)
        for device in self.devices.values():
            status = device_status(device.type, device.conn, device.conn_at, device.last_seen, now)
            if status != device.shown:
                device.shown = status
                self.hub.publish("status", {"device_id": device.device_id, "status": status})

    async def tick(self) -> None:
        while True:
            await asyncio.sleep(TICK_S)
            try:
                now = int(time.time() * 1000)
                due = self.engine.on_tick(now, lambda d: (self.devices[d].type, self.devices[d].room))
                await self.flush_alerts(due)
                self.publish_status_changes()
            except Exception:
                log.exception("주기 작업 실패")

    def handle_status(self, parts: list[str], payload: bytes, received_at: int, device_rows: dict,
                      retained: bool = False) -> None:
        room, kind, device_id, _ = parts
        text = payload.decode("utf-8", errors="replace").strip()
        if text not in ("online", "offline"):
            self.stats["invalid"] += 1
            self.stats["invalid:bad_status"] += 1
            return
        device = self.touch_device(device_id, kind, room, device_rows)
        # 보관된(retained) status 는 "지금 막 online 이 됐다"가 아니라 예전에 발행된 값이다.
        # 그 수신 시각을 stale 기준으로 쓰면, 앱이 재시작할 때마다 조용한 기기가 30초 동안 online 으로 보인다.
        device.conn, device.conn_at = text, (None if retained else received_at)
        self.stats["status"] += 1

    def touch_device(self, device_id: str, kind: str, room: str, device_rows: dict) -> Device:
        """기기를 목록에 올린다. 방 · 종류는 코드에 적지 않고 토픽에서 읽은 값을 쓴다."""
        device = self.devices.get(device_id)
        if device is None:
            device = self.devices[device_id] = Device(device_id, kind, room)
            device_rows[device_id] = (device_id, kind, room)
        elif device.type == kind and device.room.lower() == room.lower():
            pass      # 대소문자만 다른 방 이름은 기기 쪽 표기 실수로 보고 처음 등록한 이름을 유지한다
        elif (device.type, device.room) != (kind, room):
            device.type, device.room = kind, room
            device_rows[device_id] = (device_id, kind, room)
        return device

    async def report(self) -> None:
        while True:
            await asyncio.sleep(STATS_EVERY_S)
            log.info("통계 %s 대기열=%d 기기=%d", dict(sorted(self.stats.items())),
                     self.queue.qsize(), len(self.devices))
