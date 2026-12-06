"""입력 검증(CONTRACT.md 4절) 단위 테스트.  실행: pytest (저장소 루트에서)"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

from validation import Invalid, parse_reading  # noqa: E402


def payload(data, **override) -> bytes:
    msg = {"device_id": "x-01", "type": "x", "room": "room", "seq": 1, "ts": 1795447040538, "data": data}
    msg.update(override)
    return json.dumps(msg).encode()


IMU_OK = [0.01, 0.02, 0.98, 1.0, -2.0, 0.5]


@pytest.mark.parametrize("kind, data", [
    ("env", {"temperature": 24.5, "humidity": 40}),
    ("env", {"temperature": -40, "humidity": 100}),        # 경계값은 허용
    ("co2", {"co2": 10000}),
    ("occupancy", {"count": 60, "capacity": 31}),          # 정원 초과는 경보 대상이지 잘못된 값이 아니다
    ("power", {"power": 0, "energy": 123456.7}),
    ("door", {"state": "open"}),
    ("vent", {"state": "off", "power": 0, "last_cmd": None}),
    ("imu", {"hz": 50, "fields": ["ax", "ay", "az", "gx", "gy", "gz"], "samples": [IMU_OK]}),
])
def test_valid(kind, data):
    assert parse_reading(kind, payload(data))["data"] == data


@pytest.mark.parametrize("kind, raw, reason", [
    ("co2", b'{"device_id": "co2-01", "seq": 1, "ts": 1, "data": {"co2"', "not_json"),
    ("co2", b"[1, 2]", "not_object"),
    ("co2", b'{"device_id": "co2-01", "seq": 1, "ts": 1}', "missing_data"),
    ("co2", b'{"seq": 1, "ts": 1, "data": {"co2": 1}}', "missing_device_id"),
    ("co2", payload({"co2": 500}, seq="7"), "bad_seq_or_ts"),
    ("co2", payload({"co2": 500}, seq=True), "bad_seq_or_ts"),
    ("co2", payload({}), "bad_data"),
    ("co2", payload({"co2": "N/A"}), "not_number"),
    ("co2", payload({"co2": 99999}), "out_of_range"),
    ("env", payload({"temperature": 200, "humidity": 40}), "out_of_range"),
    ("env", payload({"temperature": 20, "humidity": -1}), "out_of_range"),
    ("power", payload({"power": 10, "energy": -5}), "out_of_range"),
    ("door", payload({"state": "ajar"}), "bad_state"),
    ("vent", payload({"state": "maybe", "power": 0}), "bad_state"),
    ("vent", payload({"state": "on", "power": 99999}), "out_of_range"),
    ("imu", payload({"hz": 50, "samples": []}), "bad_samples"),
    ("imu", payload({"hz": 50, "samples": [[1, 2, 3]]}), "bad_samples"),
    ("imu", payload({"hz": 50, "samples": [[17, 0, 0, 0, 0, 0]]}), "out_of_range"),
    ("imu", payload({"hz": 50, "samples": [[0, 0, 1, 0, 2001, 0]]}), "out_of_range"),
])
def test_invalid(kind, raw, reason):
    with pytest.raises(Invalid) as e:
        parse_reading(kind, raw)
    assert e.value.args[0] == reason


@pytest.mark.parametrize("field, value", [("seq", 2 ** 70), ("seq", -(2 ** 70)), ("ts", 2 ** 63), ("ts", 1e300)])
def test_number_too_big_for_storage(field, value):
    """SQLite INTEGER(64비트)에 못 넣는 seq · ts 는 버린다 — 저장 단계에서 예외가 나면 묶음 전체를 잃는다."""
    body = {"device_id": "co2-01", "seq": 1, "ts": 1_795_000_000_000, "data": {"co2": 500}}
    body[field] = value
    with pytest.raises(Invalid):
        parse_reading("co2", json.dumps(body).encode())


def test_deeply_nested_payload_is_invalid():
    with pytest.raises(Invalid):
        parse_reading("co2", b"[" * 50000 + b"]" * 50000)
