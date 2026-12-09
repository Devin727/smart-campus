"""REST 계약(CONTRACT.md 1 · 2절) 테스트. 브로커 없이 임시 DB 로 돌린다."""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

os.environ["DB_PATH"] = str(Path(tempfile.mkdtemp()) / "test.db")
os.environ["VIEWER_PW"] = "viewer-pass"
os.environ["MANAGER_PW"] = "manager-pass"
os.environ["MQTT_HOST"] = "127.0.0.1"
os.environ["MQTT_PORT"] = "1"          # 아무도 듣지 않는 포트 — 접속은 실패하고 앱은 그대로 뜬다

import jwt  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import config  # noqa: E402
import db  # noqa: E402
import main  # noqa: E402

N = 12
T0 = 1_795_000_000_000


@pytest.fixture(scope="module")
def client():
    conn = db.connect(config.DB_PATH)
    rows = [("co2-01", seq, T0 + seq, T0 + seq * 1000, json.dumps({"co2": 800 + seq})) for seq in range(1, N + 1)]
    rows.append(("door-01", 3, T0, T0, json.dumps({"state": "open"})))
    db.save_batch(conn, [("co2-01", "co2", "roomA"), ("door-01", "door", "roomB"), ("vent-01", "vent", "roomA")], rows)
    conn.close()
    with TestClient(main.app) as c:
        c.app.state.ingest.devices["co2-01"].last_seen = int(time.time() * 1000)
        yield c


def token(client, name="viewer"):
    r = client.post("/api/v1/auth/login", json={"username": name, "password": f"{name}-pass"})
    assert r.status_code == 200
    return r.json()["access_token"]


def get(client, path, **params):
    return client.get(f"/api/v1{path}", params=params, headers={"Authorization": f"Bearer {token(client)}"})


def test_health(client):
    r = client.get("/api/v1/health")
    assert (r.status_code, r.json()) == (200, {"status": "ok"})


@pytest.mark.parametrize("name", ["viewer", "manager"])
def test_login(client, name):
    body = client.post("/api/v1/auth/login", json={"username": name, "password": f"{name}-pass"}).json()
    assert body["token_type"] == "bearer" and body["role"] == name
    claims = jwt.decode(body["access_token"], config.JWT_SECRET, algorithms=["HS256"])
    assert claims["sub"] == name and claims["role"] == name and claims["exp"] > time.time()


@pytest.mark.parametrize("body, code", [
    ({"username": "viewer", "password": "wrong"}, 401),
    ({"username": "nobody", "password": "viewer-pass"}, 401),
    ({"username": "viewer"}, 422),
    ({"username": "viewer", "password": ""}, 422),
])
def test_login_rejected(client, body, code):
    assert client.post("/api/v1/auth/login", json=body).status_code == code


@pytest.mark.parametrize("path", ["/devices", "/readings?device_id=co2-01", "/alerts"])
def test_token_required(client, path):
    assert client.get(f"/api/v1{path}").status_code == 401
    assert client.get(f"/api/v1{path}", headers={"Authorization": "Bearer x.y.z"}).status_code == 401
    forged = jwt.encode({"sub": "manager", "role": "manager", "exp": time.time() + 60}, "k" * 32, algorithm="HS256")
    assert client.get(f"/api/v1{path}", headers={"Authorization": f"Bearer {forged}"}).status_code == 401
    expired = jwt.encode({"sub": "viewer", "role": "viewer", "exp": time.time() - 60}, config.JWT_SECRET,
                         algorithm="HS256")
    assert client.get(f"/api/v1{path}", headers={"Authorization": f"Bearer {expired}"}).status_code == 401


def test_devices(client):
    items = get(client, "/devices").json()
    assert [d["device_id"] for d in items] == ["co2-01", "door-01", "vent-01"]
    assert items[0] == {"device_id": "co2-01", "type": "co2", "room": "roomA", "status": "online",
                        "last_seen": items[0]["last_seen"]}
    assert items[1]["last_seen"] == T0 and items[1]["status"] == "online"     # door 는 오래 조용해도 stale 이 아니다
    assert items[2]["last_seen"] is None and items[2]["status"] == "online"   # 데이터가 없어도 목록에 나온다


def test_readings_pages(client):
    seen, cursor = [], None
    for _ in range(10):
        params = {"device_id": "co2-01", "limit": 5}
        if cursor:
            params["cursor"] = cursor
        body = get(client, "/readings", **params).json()
        assert len(body["items"]) <= 5
        seen += [i["seq"] for i in body["items"]]
        cursor = body["next"]
        if cursor is None:
            break
    assert seen == list(range(1, N + 1))


def test_readings_item_and_range(client):
    body = get(client, "/readings", device_id="co2-01").json()
    assert body["next"] is None and len(body["items"]) == N
    assert body["items"][0] == {"device_id": "co2-01", "seq": 1, "ts": T0 + 1, "received_at": T0 + 1000,
                                "data": {"co2": 801}}
    ranged = get(client, "/readings", **{"device_id": "co2-01", "from": T0 + 3000, "to": T0 + 5000}).json()
    assert [i["seq"] for i in ranged["items"]] == [3, 4, 5]
    exact = get(client, "/readings", device_id="co2-01", limit=N).json()
    assert exact["next"] is None                      # 딱 맞게 끝나면 빈 다음 페이지를 만들지 않는다
    assert len(get(client, "/readings", device_id="co2-01", limit=99999).json()["items"]) == N


@pytest.mark.parametrize("params, code", [
    ({}, 422),
    ({"device_id": "nope-99"}, 404),
    ({"device_id": "co2-01", "limit": 0}, 422),
    ({"device_id": "co2-01", "limit": "abc"}, 422),
    ({"device_id": "co2-01", "from": "yesterday"}, 422),
    ({"device_id": "co2-01", "cursor": "!!!"}, 422),
])
def test_readings_errors(client, params, code):
    r = get(client, "/readings", **params)
    assert r.status_code == code and isinstance(r.json(), dict)


def test_alerts_empty(client):
    assert get(client, "/alerts").json() == {"items": []}
    assert get(client, "/alerts", **{"from": "x"}).status_code == 422


def test_events_needs_query_token(client):
    assert client.get("/api/v1/events").status_code == 401
    assert client.get("/api/v1/events", params={"token": "x.y.z"}).status_code == 401
    # 헤더로는 인증되지 않는다 — 이 경로는 쿼리의 token 만 본다
    assert client.get("/api/v1/events", headers={"Authorization": f"Bearer {token(client)}"}).status_code == 401


def post_cmd(client, device_id, body, name="manager", key=None):
    headers = {"Authorization": f"Bearer {token(client, name)}"}
    if key:
        headers["Idempotency-Key"] = key
    return client.post(f"/api/v1/devices/{device_id}/commands", json=body, headers=headers)


def test_command_permissions_and_validation(client):
    assert client.post("/api/v1/devices/vent-01/commands", json={"action": "on"}).status_code == 401
    assert post_cmd(client, "vent-01", {"action": "on"}, name="viewer").status_code == 403
    assert post_cmd(client, "nope-99", {"action": "on"}).status_code == 404
    assert post_cmd(client, "co2-01", {"action": "on"}).status_code == 422       # vent 가 아니다
    assert post_cmd(client, "vent-01", {"action": "toggle"}).status_code == 422
    assert post_cmd(client, "vent-01", {}).status_code == 422


def test_command_failed_is_replayed_for_same_key(client):
    # 브로커가 없으므로 결과는 failed 다. 같은 key 로 다시 보내면 cmd_id 까지 같은 응답이 와야 한다.
    first = post_cmd(client, "vent-01", {"action": "on"}, key="k-1")
    assert first.status_code == 200 and first.json()["result"] == "failed"
    assert set(first.json()) == {"cmd_id", "result", "state"}
    assert post_cmd(client, "vent-01", {"action": "on"}, key="k-1").json() == first.json()
    assert post_cmd(client, "vent-01", {"action": "on"}, key="k-2").json()["cmd_id"] != first.json()["cmd_id"]


def test_jwt_key_survives_restart(monkeypatch):
    """키를 환경 변수로 주지 않으면 파일에 둔 키를 다시 읽는다 — 재시작해도 토큰이 살아 있다."""
    monkeypatch.delenv("JWT_SECRET", raising=False)
    first = config.load_jwt_secret()
    assert len(first) >= 32
    assert config.load_jwt_secret() == first          # 두 번째 시작: 새로 만들지 않는다
    assert config.JWT_SECRET == first                 # import 때 만든 키와 같은 파일


def test_jwt_key_from_env_wins(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "x" * 40)
    assert config.load_jwt_secret() == "x" * 40


def test_meta_shows_broker_link(client):
    """앱 ↔ 브로커 연결 상태는 화면 전용 API 로만 알린다. health 와 기기 상태는 그대로다."""
    ingest = client.app.state.ingest
    assert get(client, "/meta").json()["broker"]["connected"] is False      # 테스트에는 브로커가 없다
    ingest.set_broker(True)
    up = get(client, "/meta").json()["broker"]
    assert up["connected"] is True and up["since"] <= int(time.time() * 1000)
    ingest.set_broker(False)
    down = get(client, "/meta").json()["broker"]
    assert down["connected"] is False and down["since"] >= up["since"]
    assert client.get("/api/v1/health").json() == {"status": "ok"}
    states = {d["device_id"]: d["status"] for d in get(client, "/devices").json()}
    assert states["door-01"] == "online"                                     # 브로커가 끊겨도 door 는 stale 로 바꾸지 않는다


def test_latest_restored_after_restart(client):
    """앱이 시작할 때 DB 의 마지막 측정값을 읽어 온다 — 드물게 보내는 출입문 값이 비지 않는다."""
    latest = {item["device_id"]: item for item in get(client, "/latest").json()}
    assert latest["door-01"]["data"] == {"state": "open"} and latest["door-01"]["seq"] == 3
    assert latest["co2-01"]["seq"] == N and latest["co2-01"]["data"] == {"co2": 800 + N}
    assert "vent-01" not in latest                      # 측정값이 한 번도 없던 기기는 그대로 비어 있다


@pytest.mark.parametrize("path, params", [
    ("/readings", {"device_id": "co2-01", "from": 10 ** 30}),
    ("/readings", {"device_id": "co2-01", "to": 10 ** 30}),
    ("/readings", {"device_id": "co2-01", "cursor": "MTAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMA"}),   # base64("1" + "0" * 30)
    ("/alerts", {"from": 10 ** 30}),
    ("/alerts", {"to": 10 ** 30}),
])
def test_huge_numbers_are_422_not_500(client, path, params):
    assert get(client, path, **params).status_code == 422


def test_bad_message_does_not_sink_the_batch(client):
    """묶음 저장이 실패하면 한 건씩 다시 처리한다 — 문제 메시지 하나가 정상 메시지를 끌고 가지 않는다."""
    import asyncio
    ingest = client.app.state.ingest
    now = int(time.time() * 1000)
    good = lambda seq: (f"{config.TOPIC_PREFIX}/roomC/co2/co2-77",
                        json.dumps({"device_id": "co2-77", "seq": seq, "ts": now, "data": {"co2": 600}}).encode(), now)
    real_save, calls = db.save_batch, []

    def flaky(conn, devices, readings):
        calls.append(len(readings))
        if len(readings) > 1:
            raise OverflowError("simulated")
        return real_save(conn, devices, readings)

    async def run():
        db.save_batch = flaky
        try:
            batch = [good(1), good(2), good(3)]
            try:
                await ingest.handle_batch(batch)
            except OverflowError:
                await ingest.salvage(batch)
        finally:
            db.save_batch = real_save

    client.portal.call(run)
    assert calls == [3, 1, 1, 1]
    items = get(client, "/readings", device_id="co2-77").json()["items"]
    assert [i["seq"] for i in items] == [1, 2, 3]
    assert "co2-77" in [d["device_id"] for d in get(client, "/devices").json()]   # 새 기기 등록도 살아남는다


def test_retained_status_does_not_reset_stale_clock(client):
    """앱이 다시 구독할 때 받는 보관된 online 은 stale 기준 시각을 새로 고치지 않는다."""
    ingest = client.app.state.ingest
    now = int(time.time() * 1000)
    topic = f"{config.TOPIC_PREFIX}/roomD/co2/co2-88"
    old = json.dumps({"device_id": "co2-88", "seq": 1, "ts": now - 300_000, "data": {"co2": 500}}).encode()

    async def run(retained):
        await ingest.handle_batch([(topic, old, now - 300_000, False)]) if retained is None else None
        if retained is not None:
            await ingest.handle_batch([(topic + "/status", b"online", now, retained)])

    status = lambda: next(d["status"] for d in get(client, "/devices").json() if d["device_id"] == "co2-88")
    client.portal.call(run, None)                       # 5분 전에 받은 데이터 하나
    assert status() == "stale"
    client.portal.call(run, True)                       # 보관된 online (재구독 직후)
    assert status() == "stale"
    client.portal.call(run, False)                      # 방금 실제로 다시 붙은 기기의 online
    assert status() == "online"
