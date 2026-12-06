"""입력 검증 (CONTRACT.md 4절).

브로커는 내용을 검사하지 않고 그대로 전달한다. 저장 · 경보 · SSE 에 쓰기 전에
여기서 한 번 거른다. 통과하지 못한 메시지는 이유와 함께 버린다.
"""
import json
import math

# 숫자 필드의 허용 범위 (최소, 최대)
RANGES = {
    "temperature": (-40, 85),
    "humidity": (0, 100),
    "co2": (0, 10000),
    "count": (0, 1000),
    "capacity": (0, 1000),
    "power": (0, 20000),
    "energy": (0, math.inf),
}
STATES = {"door": ("open", "closed"), "vent": ("on", "off")}
ACCEL_MAX = 16      # imu 샘플 앞 3개(가속도)의 절댓값 한계
GYRO_MAX = 2000     # imu 샘플 뒤 3개(자이로)의 절댓값 한계
REQUIRED = ("device_id", "seq", "ts", "data")


class Invalid(Exception):
    """검증 실패. args[0] 은 통계에 쓰는 짧은 이유."""


def is_number(v) -> bool:
    # bool 은 int 의 하위 타입이라 따로 막는다. NaN · Infinity 도 숫자로 치지 않는다.
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


INT64 = 2 ** 63


def parse_reading(kind: str, payload: bytes) -> dict:
    """측정값 메시지를 검증해 dict 로 돌려준다. 문제가 있으면 Invalid.

    kind 는 토픽의 종류 칸(env, co2, ...)이다.
    """
    try:
        msg = json.loads(payload)
    except (ValueError, UnicodeDecodeError, RecursionError):
        # RecursionError: 괄호를 수만 겹 중첩한 payload. 걸러 내지 않으면 같은 묶음의 정상 메시지까지 버려진다.
        raise Invalid("not_json")
    if not isinstance(msg, dict):
        raise Invalid("not_object")
    for key in REQUIRED:
        if key not in msg:
            raise Invalid(f"missing_{key}")
    if not is_number(msg["seq"]) or not is_number(msg["ts"]):
        raise Invalid("bad_seq_or_ts")
    if int(msg["seq"]) != msg["seq"]:
        raise Invalid("bad_seq_or_ts")
    # SQLite 의 INTEGER 는 64비트다. 넘는 값은 저장할 때 예외가 나 묶음 전체를 잃으므로 여기서 거른다.
    if not (-INT64 <= msg["seq"] < INT64 and -INT64 <= msg["ts"] < INT64):
        raise Invalid("bad_seq_or_ts")
    data = msg["data"]
    if not isinstance(data, dict) or not data:
        raise Invalid("bad_data")
    check_data(kind, data)
    return msg


def check_data(kind: str, data: dict) -> None:
    # 범위가 정해진 필드는 기기 종류와 관계없이 숫자여야 하고 범위 안이어야 한다
    for field, (low, high) in RANGES.items():
        if field in data:
            value = data[field]
            if not is_number(value):
                raise Invalid("not_number")
            if not low <= value <= high:
                raise Invalid("out_of_range")
    if kind in STATES and data.get("state") not in STATES[kind]:
        raise Invalid("bad_state")
    if kind == "imu":
        check_imu_samples(data.get("samples"))


def check_imu_samples(samples) -> None:
    if not isinstance(samples, list) or not samples:
        raise Invalid("bad_samples")
    for row in samples:
        if not isinstance(row, list) or len(row) < 6 or not all(is_number(x) for x in row[:6]):
            raise Invalid("bad_samples")
        if any(abs(x) > ACCEL_MAX for x in row[:3]) or any(abs(x) > GYRO_MAX for x in row[3:6]):
            raise Invalid("out_of_range")
