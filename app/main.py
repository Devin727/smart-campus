"""스마트 캠퍼스 IoT 서비스 — FastAPI 앱.

화면 · REST · SSE 를 같은 포트(같은 origin)로 내보낸다.
API 라우트를 먼저 등록하고, 정적 파일은 맨 마지막에 mount 한다.
"""
import asyncio
import logging
import re
import signal
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

import api
import config
import db
from ingest import Ingest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


class HideToken(logging.Filter):
    """접근 로그의 URL 에서 ?token=<JWT> 를 가린다. SSE 는 토큰을 쿼리로 받기 때문이다."""
    pattern = re.compile(r"(token=)[^&\s]+")

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(self.pattern.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args)
        return True


logging.getLogger("uvicorn.access").addFilter(HideToken())


def end_streams_on_signal(hub) -> None:
    """종료 신호를 받으면 SSE 스트림부터 끝낸다.

    uvicorn 은 종료할 때 "열린 연결이 닫히기를 기다린 뒤" lifespan 종료 코드를 실행한다. SSE 는 스스로 끝나지
    않으므로, 브라우저가 하나라도 붙어 있으면 종료 절차(MQTT DISCONNECT, DB 닫기)에 도달하지 못하고
    유예 시간이 지나 SIGKILL 로 죽는다. uvicorn 의 신호 처리기 앞에 스트림을 끝내는 일을 끼워 넣는다.
    """
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        previous = signal.getsignal(sig)
        if not callable(previous):
            continue                      # 테스트처럼 uvicorn 없이 뜬 경우

        def handler(signum, frame, previous=previous):
            loop.call_soon_threadsafe(hub.close)
            previous(signum, frame)

        try:
            signal.signal(sig, handler)
        except ValueError:
            return                        # 주 스레드가 아니면 신호 처리기를 바꿀 수 없다 (테스트)


@asynccontextmanager
async def lifespan(app: FastAPI):
    conn = db.connect(config.DB_PATH)
    app.state.ingest = Ingest(conn)
    await app.state.ingest.start()
    end_streams_on_signal(app.state.ingest.hub)
    yield
    await app.state.ingest.stop()
    conn.close()


app = FastAPI(title="Smart Campus IoT", lifespan=lifespan)
app.include_router(api.router)

# "/" 에 mount 하면 그 뒤에 등록한 라우트를 가리므로 반드시 마지막에 둔다
app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="static")
