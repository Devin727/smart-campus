"""기기 상태 판정(CONTRACT.md 3절) 단위 테스트."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

from status import device_status  # noqa: E402

NOW = 1_000_000


@pytest.mark.parametrize("kind, conn, conn_at, last_seen, want", [
    ("co2", "online", NOW - 500_000, NOW - 1_000, "online"),
    ("co2", "online", NOW - 500_000, NOW - 30_000, "online"),     # 정확히 30초는 아직 아니다
    ("co2", "online", NOW - 500_000, NOW - 30_001, "stale"),
    ("co2", None, None, NOW - 1_000, "online"),                   # status 를 못 받았어도 데이터가 오면 online
    ("co2", None, None, NOW - 31_000, "stale"),
    ("co2", "offline", NOW - 1_000, NOW - 500, "offline"),        # 마지막 status 가 우선
    ("co2", "online", NOW - 1_000, NOW - 60_000, "online"),       # 방금 돌아온 기기 — 첫 데이터를 기다리는 중
    ("co2", "online", NOW - 31_000, None, "stale"),               # online 이라더니 데이터가 한 번도 없음
    ("co2", "online", NOW - 1_000, None, "online"),
    ("vent", "online", NOW - 500_000, NOW - 60_000, "online"),    # vent 는 90초
    ("vent", "online", NOW - 500_000, NOW - 90_001, "stale"),
    ("door", "online", NOW - 500_000, NOW - 900_000, "online"),   # door 는 stale 판정 안 함
    ("door", "offline", NOW - 1_000, NOW - 900_000, "offline"),
])
def test_device_status(kind, conn, conn_at, last_seen, want):
    assert device_status(kind, conn, conn_at, last_seen, NOW) == want
