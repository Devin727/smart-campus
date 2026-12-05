"""경보 구간(CONTRACT.md 5절) 단위 테스트."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

from alerts import AlertEngine, check  # noqa: E402

S = 1000
HOT, COOL = {"temperature": 31.0, "humidity": 40}, {"temperature": 24.0, "humidity": 40}
INFO = lambda device_id: ("door", "roomB")  # noqa: E731


@pytest.mark.parametrize("kind, data, hit", [
    ("env", {"temperature": 30.0, "humidity": 40}, True),          # 경계값 포함
    ("env", {"temperature": 29.99, "humidity": 40}, False),
    ("env", {"humidity": 40}, False),                              # 필드가 없으면 만족하지 않음
    ("co2", {"co2": 2500}, True),
    ("co2", {"co2": 2499}, False),
    ("power", {"power": 600, "energy": 1}, True),
    ("power", {"power": 599.9, "energy": 1}, False),
    ("occupancy", {"count": 32, "capacity": 31}, True),
    ("occupancy", {"count": 31, "capacity": 31}, False),           # 정원과 같으면 초과가 아니다
    ("imu", {"samples": [[0, 0, 1, 0, 0, 0], [1.5, 1.5, 1.5, 0, 0, 0]]}, True),   # 샘플 하나라도
    ("imu", {"samples": [[0, 0, 2.49, 0, 0, 0]]}, False),
    ("vent", {"state": "on", "power": 900}, False),                # vent 는 경보 대상이 아니다
])
def test_check(kind, data, hit):
    assert (check(kind, data) is not None) == hit


def feed(engine, steps, kind="env", device_id="env-01"):
    """steps: [(초, data)] → 경보가 난 시각(초) 목록"""
    out = []
    for sec, data in steps:
        alert = engine.on_reading(device_id, kind, "roomA", data, sec * S)
        if alert:
            assert alert["started_at"] == sec * S
            out.append(sec)
    return out


def test_one_alert_per_episode():
    engine = AlertEngine()
    assert feed(engine, [(0, COOL), (5, HOT), (10, HOT), (15, HOT), (20, COOL)]) == [5]


def test_recur_within_60s_is_same_episode():
    engine = AlertEngine()
    assert feed(engine, [(5, HOT), (20, COOL), (80, HOT), (85, COOL)]) == [5]          # 끝난 뒤 정확히 60초
    # 이어진 구간이 85초에 끝났으므로 다음 기준은 85초다
    assert feed(engine, [(146, HOT)]) == [146]                                        # 61초 뒤 → 새 구간


def test_devices_are_independent():
    engine = AlertEngine()
    assert feed(engine, [(1, HOT)], device_id="env-01") == [1]
    assert feed(engine, [(2, HOT)], device_id="env-02") == [2]
    assert feed(engine, [(3, {"co2": 3000})], kind="co2", device_id="co2-01") == [3]


def test_alert_fields():
    alert = AlertEngine().on_reading("occupancy-01", "occupancy", "roomA", {"count": 40, "capacity": 31}, 7 * S)
    assert alert == {"type": "over_capacity", "device_id": "occupancy-01", "room": "roomA",
                     "started_at": 7 * S, "message": "재실 40명 (정원 31명)"}


def test_door_open_long():
    engine = AlertEngine()
    door = lambda sec, state: engine.on_reading("door-01", "door", "roomB", {"state": state}, sec * S)  # noqa: E731
    assert door(0, "closed") is None
    assert door(10, "open") is None
    assert door(60, "open") is None                       # 다시 open 이 와도 처음 열린 시각을 유지한다
    assert engine.on_tick(129 * S, INFO) == []
    alerts = engine.on_tick(131 * S, INFO)
    assert [(a["type"], a["started_at"]) for a in alerts] == [("door_open_long", 130 * S)]   # 구간 시작 = 열린 지 120초
    assert engine.on_tick(200 * S, INFO) == []            # 같은 구간에서 또 내지 않는다
    assert door(210, "closed") is None
    assert door(220, "open") is None
    assert engine.on_tick(339 * S, INFO) == []
    assert len(engine.on_tick(340 * S, INFO)) == 1        # 닫았다 다시 연 것은 새 구간


def test_door_closed_before_120s_no_alert():
    engine = AlertEngine()
    engine.on_reading("door-01", "door", "roomB", {"state": "open"}, 0)
    engine.on_reading("door-01", "door", "roomB", {"state": "closed"}, 119 * S)
    assert engine.on_tick(500 * S, INFO) == []


def test_dirty_rows_for_persistence():
    engine = AlertEngine()
    feed(engine, [(5, HOT)])
    assert engine.take_dirty() == [("env-01", 1, None, None)]
    feed(engine, [(6, HOT)])
    assert engine.take_dirty() == []                      # 상태가 안 바뀌면 쓸 것이 없다
    feed(engine, [(9, COOL)])
    assert engine.take_dirty() == [("env-01", 0, 9 * S, None)]
