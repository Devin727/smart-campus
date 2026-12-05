"""SSE 허브: 이벤트를 접속 중인 모든 브라우저에 내보낸다.

SSE 메시지 형식:  "event: <이름>\\n" + "data: <JSON 한 줄>\\n" + 빈 줄.  빈 줄이 메시지의 끝이다.
"""
import asyncio
import json
import logging

log = logging.getLogger("sse")

QUEUE_MAX = 2000        # 접속 하나가 밀릴 수 있는 한도. 넘으면 그 접속만 끊는다 (서버 메모리 보호)
PING_EVERY_S = 15       # 데이터가 없어도 연결이 살아 있음을 알리는 주석 줄


def format_event(event: str, data) -> str:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {text}\n\n"


class Hub:
    def __init__(self):
        self.clients: set[asyncio.Queue] = set()

    def publish(self, event: str, data) -> None:
        """이벤트 루프에서만 부른다. 느린 접속 때문에 수집이 멈추지 않도록 기다리지 않는다."""
        if not self.clients:
            return
        chunk = format_event(event, data)
        for queue in list(self.clients):
            try:
                queue.put_nowait(chunk)
            except asyncio.QueueFull:
                self.clients.discard(queue)
                self._force_end(queue)
                log.warning("느린 SSE 접속을 끊음 (대기 %d건 초과)", QUEUE_MAX)

    @staticmethod
    def _force_end(queue: asyncio.Queue) -> None:
        while not queue.empty():
            queue.get_nowait()
        queue.put_nowait(None)

    def close(self) -> None:
        """서버 종료: 열려 있는 스트림을 모두 끝낸다."""
        for queue in list(self.clients):
            self._force_end(queue)
        self.clients.clear()

    async def stream(self):
        queue: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_MAX)
        self.clients.add(queue)
        try:
            yield ": connected\n\n"            # 헤더와 함께 바로 내보내 연결이 열렸음을 알린다
            while True:
                try:
                    chunk = await asyncio.wait_for(queue.get(), timeout=PING_EVERY_S)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                if chunk is None:
                    return
                yield chunk
        finally:
            self.clients.discard(queue)        # 브라우저가 끊으면 여기로 온다
