"""스마트 캠퍼스 IoT 서비스 — FastAPI 앱.

화면 · REST · SSE 를 같은 포트(같은 origin)로 내보낸다.
API 라우트를 먼저 등록하고, 정적 파일은 맨 마지막에 mount 한다.
"""
import logging
import re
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


@asynccontextmanager
async def lifespan(app: FastAPI):
    conn = db.connect(config.DB_PATH)
    app.state.ingest = Ingest(conn)
    await app.state.ingest.start()
    yield
    await app.state.ingest.stop()
    conn.close()


app = FastAPI(title="Smart Campus IoT", lifespan=lifespan)
app.include_router(api.router)

# "/" 에 mount 하면 그 뒤에 등록한 라우트를 가리므로 반드시 마지막에 둔다
app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="static")
