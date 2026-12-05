"""기기 상태 판정 (CONTRACT.md 3절). 조회하는 순간의 시각으로 계산한다.

    offline : 마지막 status 메시지가 "offline"
    stale   : online 인데 마지막 데이터 뒤로 기준 시간 넘게 조용함
    online  : 그 밖
"""

STALE_AFTER_MS = 30_000                                   # 기본 기준
STALE_AFTER_BY_TYPE = {"vent": 90_000, "door": None}      # vent 는 느리게 보낸다 · door 는 판정하지 않는다


def device_status(kind: str, conn: str | None, conn_at: int | None, last_seen: int | None, now: int) -> str:
    if conn == "offline":
        return "offline"
    limit = STALE_AFTER_BY_TYPE.get(kind, STALE_AFTER_MS)
    if limit is None:
        return "online"
    # 기준 시각 = 마지막 데이터 수신 시각과 "online" 을 받은 시각 중 늦은 쪽.
    # 끊겼다 돌아온 기기는 마지막 데이터가 오래됐어도 방금 online 이 됐으므로 stale 이 아니다.
    marks = [t for t in (last_seen, conn_at if conn == "online" else None) if t is not None]
    if marks and now - max(marks) > limit:
        return "stale"
    return "online"
