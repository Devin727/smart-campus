"""SQLite 저장소. 표준 sqlite3 만 쓰고, SQL 값은 모두 ? 로 바인딩한다."""
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    device_id   TEXT    NOT NULL,
    seq         INTEGER NOT NULL,
    ts          INTEGER NOT NULL,   -- 기기가 보낸 시각 (epoch ms, 어긋날 수 있다)
    received_at INTEGER NOT NULL,   -- 서버가 받은 시각 (epoch ms, 판정 기준)
    data        TEXT    NOT NULL,   -- 기기가 보낸 data 를 JSON 그대로
    PRIMARY KEY (device_id, seq)    -- 같은 (기기, seq) 는 한 번만 — 중복 제거의 마지막 방어선
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_readings_received ON readings (device_id, received_at);

CREATE TABLE IF NOT EXISTS devices (
    device_id TEXT PRIMARY KEY,
    type      TEXT NOT NULL,
    room      TEXT NOT NULL
);
"""


def connect(path: str) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    # 쓰기는 이벤트 루프를 막지 않으려고 작업 스레드에서 실행한다 → 스레드 검사 해제
    conn = sqlite3.connect(path, check_same_thread=False, timeout=10)
    conn.row_factory = sqlite3.Row
    # WAL: 쓰는 중에도 읽기(REST 조회)가 막히지 않는다
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.executescript(SCHEMA)
    return conn


def load_devices(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """재시작 때 기기 목록과 마지막 수신 시각을 복원한다."""
    return conn.execute(
        """
        SELECT d.device_id, d.type, d.room,
               (SELECT MAX(r.received_at) FROM readings r WHERE r.device_id = d.device_id) AS last_seen
        FROM devices d
        """
    ).fetchall()


def save_batch(conn: sqlite3.Connection, devices: list[tuple], readings: list[tuple]) -> list[bool]:
    """한 묶음을 트랜잭션 하나로 저장한다. readings 각 행이 새로 들어갔는지를 돌려준다.

    INSERT OR IGNORE 는 PRIMARY KEY 가 겹치면 조용히 건너뛴다. rowcount 가 0 이면 중복이다.
    """
    inserted = []
    with conn:
        conn.executemany(
            """
            INSERT INTO devices (device_id, type, room) VALUES (?, ?, ?)
            ON CONFLICT (device_id) DO UPDATE SET type = excluded.type, room = excluded.room
            """,
            devices,
        )
        for row in readings:
            cur = conn.execute(
                "INSERT OR IGNORE INTO readings (device_id, seq, ts, received_at, data) VALUES (?, ?, ?, ?, ?)",
                row,
            )
            inserted.append(cur.rowcount == 1)
    return inserted
