"""경보 규칙과 구간(episode) 관리 (CONTRACT.md 5절). MQTT · DB · 시계에 의존하지 않는 순수 로직이다.

    조건을 만족하는 메시지가 오면 구간 시작 → 경보 1건
    만족하지 않는 메시지가 오면 구간 끝
    끝난 뒤 60초 안에 다시 만족하면 같은 구간 → 경보를 또 내지 않는다

시각은 모두 서버가 메시지를 받은 시각(epoch ms)이다. 기기의 ts 는 어긋날 수 있어 쓰지 않는다.
"""
import math
from dataclasses import dataclass

MERGE_GAP_MS = 60_000          # 구간이 끝나고 이 시간 안에 다시 시작하면 같은 구간
DOOR_OPEN_LONG_MS = 120_000    # 문이 이만큼 열려 있으면 그 시점이 구간 시작
FALL_G = 2.5

# 기기 종류 → 경보 종류
ALERT_OF_KIND = {"env": "overheat", "co2": "co2_high", "power": "overload",
                 "occupancy": "over_capacity", "door": "door_open_long", "imu": "fall"}


def peak_g(data: dict) -> float:
    return max(math.sqrt(s[0] ** 2 + s[1] ** 2 + s[2] ** 2) for s in data["samples"])


def check(kind: str, data: dict) -> str | None:
    """메시지 하나가 경보 조건을 만족하면 사람이 읽을 설명을, 아니면 None 을 돌려준다 (door 제외)."""
    try:
        if kind == "env" and data["temperature"] >= 30.0:
            return f"온도 {data['temperature']}°C"
        if kind == "co2" and data["co2"] >= 2500:
            return f"CO2 {data['co2']}ppm"
        if kind == "power" and data["power"] >= 600:
            return f"전력 {data['power']}W"
        if kind == "occupancy" and data["count"] > data["capacity"]:
            return f"재실 {data['count']}명 (정원 {data['capacity']}명)"
        if kind == "imu" and (g := peak_g(data)) >= FALL_G:
            return f"충격 {g:.2f}g"
    except (KeyError, TypeError, IndexError, ValueError):
        pass          # 필요한 필드가 없는 메시지는 "만족하지 않음" 으로 본다
    return None


@dataclass
class Episode:
    """기기 하나의 구간 상태. 기기 종류마다 경보 종류가 하나라서 기기당 하나면 된다."""
    active: bool = False              # 지금 구간 안인가 (이미 경보를 냈는가)
    last_end: int | None = None       # 직전 구간이 끝난 시각
    open_since: int | None = None     # door 전용: 닫힘 없이 열려 있기 시작한 시각


class AlertEngine:
    def __init__(self):
        self.episodes: dict[str, Episode] = {}
        self.dirty: set[str] = set()          # 상태가 바뀌어 DB 에 다시 써야 하는 기기

    def on_reading(self, device_id: str, kind: str, room: str, data: dict, t: int) -> dict | None:
        """검증을 통과한 새 메시지 하나를 반영한다. 새 구간이 시작됐으면 경보를 돌려준다."""
        if kind not in ALERT_OF_KIND:
            return None
        ep = self.episodes.setdefault(device_id, Episode())
        if kind == "door":
            if data.get("state") == "open":
                if ep.open_since is None:          # 이미 열려 있으면 처음 열린 시각을 유지한다
                    ep.open_since = t
                    self.dirty.add(device_id)
            else:
                if ep.open_since is not None:
                    ep.open_since = None
                    self.dirty.add(device_id)
                self._end(device_id, ep, t)
            return None                            # door 경보는 시간이 흘러야 나므로 on_tick 에서 낸다
        message = check(kind, data)
        if message is None:
            self._end(device_id, ep, t)
            return None
        return self._begin(device_id, ep, kind, room, t, message)

    def on_tick(self, now: int, device_info) -> list[dict]:
        """주기적으로 불러 "열린 지 120초" 를 넘긴 문을 찾는다. device_info(device_id) → (kind, room)."""
        out = []
        for device_id, ep in self.episodes.items():
            if ep.open_since is not None and not ep.active and now - ep.open_since >= DOOR_OPEN_LONG_MS:
                kind, room = device_info(device_id)
                alert = self._begin(device_id, ep, kind, room, ep.open_since + DOOR_OPEN_LONG_MS,
                                    f"문이 {DOOR_OPEN_LONG_MS // 1000}초 넘게 열려 있음")
                if alert:
                    out.append(alert)
        return out

    def _begin(self, device_id: str, ep: Episode, kind: str, room: str, t: int, message: str) -> dict | None:
        if ep.active:
            return None                            # 같은 구간이 이어지는 중
        ep.active = True
        self.dirty.add(device_id)
        if ep.last_end is not None and t - ep.last_end <= MERGE_GAP_MS:
            return None                            # 60초 안의 재발 — 앞 구간에 이어 붙인다
        return {"type": ALERT_OF_KIND[kind], "device_id": device_id, "room": room,
                "started_at": t, "message": message}

    def _end(self, device_id: str, ep: Episode, t: int) -> None:
        if ep.active:
            ep.active = False
            ep.last_end = t
            self.dirty.add(device_id)

    def take_dirty(self) -> list[tuple]:
        """DB 에 쓸 행 (device_id, active, last_end, open_since) 을 꺼내고 표시를 지운다."""
        rows = [(d, int(self.episodes[d].active), self.episodes[d].last_end, self.episodes[d].open_since)
                for d in sorted(self.dirty)]
        self.dirty.clear()
        return rows
