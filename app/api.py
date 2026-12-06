"""REST API (CONTRACT.md 2절). 모든 경로는 /api/v1 아래에 있다."""
import base64
import binascii
import json
import sqlite3
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

import auth
import config
import db
from status import device_status

router = APIRouter(prefix="/api/v1")

LIMIT_DEFAULT = 1000
LIMIT_MAX = 10000
# 상한은 SQLite INTEGER(64비트)다. 넘는 값은 쿼리에서 예외가 나 500 이 되므로 여기서 422 로 돌려보낸다.
INT64_MAX = 2 ** 63 - 1
EpochMs = Annotated[int | None, Query(ge=0, le=INT64_MAX)]


def get_db():
    conn = db.connect_read(config.DB_PATH)
    try:
        yield conn
    finally:
        conn.close()


DB = Annotated[sqlite3.Connection, Depends(get_db)]


# ── 인증 ─────────────────────────────────────────────────────────────────────
class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=50)
    password: str = Field(min_length=1, max_length=128)


@router.get("/health")
def health() -> dict:
    return {"status": "ok"}


@router.post("/auth/login")
def login(body: Credentials) -> dict:
    role = auth.check_login(body.username, body.password)
    if role is None:
        # 아이디가 틀렸는지 비밀번호가 틀렸는지 알려 주지 않는다
        raise auth.unauthorized()
    return {"access_token": auth.make_token(body.username, role), "token_type": "bearer", "role": role}


# ── 기기 ─────────────────────────────────────────────────────────────────────
@router.get("/devices")
def devices(request: Request, user: auth.User) -> list[dict]:
    now = int(time.time() * 1000)
    known = sorted(request.app.state.ingest.devices.values(), key=lambda d: d.device_id)
    return [{"device_id": d.device_id, "type": d.type, "room": d.room,
             "status": device_status(d.type, d.conn, d.conn_at, d.last_seen, now),
             "last_seen": d.last_seen} for d in known]


# ── 화면 전용 (계약 밖의 추가 API) ───────────────────────────────────────────
@router.get("/meta")
def meta(request: Request, user: auth.User) -> dict:
    ingest = request.app.state.ingest
    return {"student_id": config.STUDENT_ID, "topic_prefix": config.TOPIC_PREFIX,
            "username": user["username"], "role": user["role"],
            # 앱 ↔ 브로커 연결. 끊겨 있으면 화면의 값과 상태는 since 이후로 갱신되지 않은 것이다.
            "broker": {"connected": ingest.broker_up, "since": ingest.broker_since}}


@router.get("/latest")
def latest(request: Request, user: auth.User) -> list[dict]:
    """기기별 최신값. /readings 는 seq 오름차순이라 "지금 값" 을 얻기 어려워서 따로 둔다."""
    return [d.latest for d in request.app.state.ingest.devices.values() if d.latest]

# ── 측정값 ───────────────────────────────────────────────────────────────────
def encode_cursor(seq: int) -> str:
    return base64.urlsafe_b64encode(str(seq).encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> int:
    try:
        seq = int(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode())
        if abs(seq) > INT64_MAX:
            raise ValueError("cursor out of range")
        return seq
    except (ValueError, binascii.Error):
        raise HTTPException(422, "cursor 가 올바르지 않습니다.")


@router.get("/readings")
def readings(
    request: Request, conn: DB, user: auth.User,
    device_id: Annotated[str, Query(min_length=1, max_length=100)],
    frm: Annotated[int | None, Query(alias="from", ge=0, le=INT64_MAX)] = None,
    to: EpochMs = None,
    limit: Annotated[int, Query(ge=1)] = LIMIT_DEFAULT,
    cursor: Annotated[str | None, Query(max_length=64)] = None,
) -> Response:
    if device_id not in request.app.state.ingest.devices:
        raise HTTPException(404, "없는 기기입니다.")
    limit = min(limit, LIMIT_MAX)
    after_seq = decode_cursor(cursor) if cursor else None
    # 한 건 더 읽어서 다음 페이지가 있는지 판단한다
    rows = db.select_readings(conn, device_id, after_seq, frm, to, limit + 1)
    page = rows[:limit]
    next_cursor = encode_cursor(page[-1]["seq"]) if len(rows) > limit else None
    # data 는 받은 JSON 을 문자열 그대로 저장해 뒀다. 다시 파싱하지 않고 그대로 이어 붙여
    # 값이 바뀔 여지를 없애고(1.0 → 1 등) 큰 페이지의 변환 비용도 줄인다.
    head = json.dumps(device_id)
    items = ",".join(
        f'{{"device_id":{head},"seq":{r["seq"]},"ts":{r["ts"]},"received_at":{r["received_at"]},"data":{r["data"]}}}'
        for r in page)
    body = f'{{"items":[{items}],"next":{json.dumps(next_cursor)}}}'
    return Response(content=body, media_type="application/json")


# ── 경보 ─────────────────────────────────────────────────────────────────────
def alert_item(row: sqlite3.Row) -> dict:
    return {"alert_id": f"a-{row['id']}", "type": row["type"], "device_id": row["device_id"],
            "room": row["room"], "started_at": row["started_at"], "created_at": row["created_at"],
            "message": row["message"]}


@router.get("/alerts")
def alerts(conn: DB, user: auth.User,
           frm: Annotated[int | None, Query(alias="from", ge=0, le=INT64_MAX)] = None,
           to: EpochMs = None) -> dict:
    return {"items": [alert_item(r) for r in db.select_alerts(conn, frm, to)]}


# ── 제어 ─────────────────────────────────────────────────────────────────────
class CommandBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["on", "off"]


@router.post("/devices/{device_id}/commands")
async def command(
    device_id: str, body: CommandBody, request: Request, user: auth.Manager,
    idempotency_key: Annotated[str | None, Header(min_length=1, max_length=200)] = None,
) -> dict:
    ingest = request.app.state.ingest
    device = ingest.devices.get(device_id)
    if device is None:
        raise HTTPException(404, "없는 기기입니다.")
    if device.type != "vent":
        raise HTTPException(422, "제어할 수 있는 기기(vent)가 아닙니다.")
    return await ingest.commands.send(device, body.action, idempotency_key)


# ── 실시간 (SSE) ─────────────────────────────────────────────────────────────
@router.get("/events")
async def events(request: Request, token: Annotated[str | None, Query(max_length=2048)] = None) -> StreamingResponse:
    # 브라우저 EventSource 는 Authorization 헤더를 붙일 수 없어서 이 경로만 쿼리로 토큰을 받는다.
    # URL 은 로그에 남기 쉬우므로 접근 로그에서는 토큰을 가린다 (main.py).
    if not token:
        raise auth.unauthorized()
    auth.read_token(token)
    return StreamingResponse(
        request.app.state.ingest.hub.stream(),
        media_type="text/event-stream",
        # 중간 장비가 모아서 보내거나 캐시하지 않도록 한다
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
