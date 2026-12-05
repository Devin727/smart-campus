"""스마트 캠퍼스 IoT 서비스 — FastAPI 앱 (뼈대).

화면 · REST · SSE 를 같은 포트(같은 origin)로 내보낸다.
API 라우트를 먼저 등록하고, 정적 파일은 맨 마지막에 mount 한다.
"""
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.staticfiles import StaticFiles

app = FastAPI(title="Smart Campus IoT")
api = APIRouter(prefix="/api/v1")


@api.get("/health")
def health() -> dict:
    return {"status": "ok"}


app.include_router(api)

# "/" 에 mount 하면 그 뒤에 등록한 라우트를 가리므로 반드시 마지막에 둔다
app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="static")
