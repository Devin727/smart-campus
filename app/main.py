"""스마트 캠퍼스 IoT 서비스 — FastAPI 앱.

화면 · REST · SSE 를 같은 포트(같은 origin)로 내보낸다.
API 라우트를 먼저 등록하고, 정적 파일은 맨 마지막에 mount 한다.
"""
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.staticfiles import StaticFiles

import config
import db
from ingest import Ingest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    conn = db.connect(config.DB_PATH)
    app.state.ingest = Ingest(conn)
    await app.state.ingest.start()
    yield
    await app.state.ingest.stop()
    conn.close()


app = FastAPI(title="Smart Campus IoT", lifespan=lifespan)
api = APIRouter(prefix="/api/v1")


@api.get("/health")
def health() -> dict:
    return {"status": "ok"}


app.include_router(api)

# "/" 에 mount 하면 그 뒤에 등록한 라우트를 가리므로 반드시 마지막에 둔다
app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="static")
