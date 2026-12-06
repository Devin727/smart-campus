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

CREATE TABLE IF NOT EXISTS alerts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,   -- 응답에서는 "a-<id>"
    type       TEXT    NOT NULL,
    device_id  TEXT    NOT NULL,
    room       TEXT    NOT NULL,
    started_at INTEGER NOT NULL,   -- 구간이 시작된 시각 (서버 수신 시각)
    created_at INTEGER NOT NULL,   -- 경보를 만든 시각
    message    TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_alerts_created ON alerts (created_at);

-- 제어 명령 기록. Idempotency-Key 재요청에 같은 응답을 돌려주는 근거다.
CREATE TABLE IF NOT EXISTS commands (
    cmd_id     TEXT PRIMARY KEY,
    idem_key   TEXT,
    device_id  TEXT    NOT NULL,
    action     TEXT    NOT NULL,
    result     TEXT    NOT NULL,
    state      TEXT,
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_commands_key ON commands (device_id, idem_key, created_at);

-- 기기별 경보 구간 상태. 앱이 재시작돼도 같은 구간에서 경보를 또 내지 않도록 남겨 둔다.
CREATE TABLE IF NOT EXISTS episodes (
    device_id  TEXT PRIMARY KEY,
    active     INTEGER NOT NULL,
    last_end   INTEGER,
    open_since INTEGER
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


def load_latest(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """재시작 때 기기별 마지막 측정값(seq 가 가장 큰 행)을 복원한다.

    출입문처럼 바뀔 때만 보내는 기기는 재시작 뒤 다음 메시지가 올 때까지 화면 값이 비기 때문이다.
    PRIMARY KEY 가 (device_id, seq) 라서 기기마다 인덱스 끝 한 칸만 읽는다.
    """
    return conn.execute(
        """
        SELECT r.device_id, r.seq, r.ts, r.received_at, r.data
        FROM readings r
        JOIN (SELECT device_id, MAX(seq) AS seq FROM readings GROUP BY device_id) m
          ON m.device_id = r.device_id AND m.seq = r.seq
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


def connect_read(path: str) -> sqlite3.Connection:
    """조회 전용 연결. 요청마다 하나씩 열고 닫는다 (WAL 이라 쓰기와 서로 막지 않는다)."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def select_readings(conn: sqlite3.Connection, device_id: str, after_seq: int | None,
                    frm: int | None, to: int | None, limit: int) -> list[sqlite3.Row]:
    """seq 오름차순으로 limit 건. 커서는 "이 seq 보다 뒤" 조건이라 OFFSET 과 달리 뒤 페이지도 빠르다."""
    where, args = ["device_id = ?"], [device_id]
    if after_seq is not None:
        where.append("seq > ?")
        args.append(after_seq)
    if frm is not None:
        where.append("received_at >= ?")
        args.append(frm)
    if to is not None:
        where.append("received_at <= ?")
        args.append(to)
    # where 에는 위에서 고른 고정 문자열만 들어간다. 값은 전부 ? 로 바인딩한다.
    sql = f"SELECT device_id, seq, ts, received_at, data FROM readings WHERE {' AND '.join(where)} ORDER BY seq LIMIT ?"
    return conn.execute(sql, (*args, limit)).fetchall()


def select_alerts(conn: sqlite3.Connection, frm: int | None, to: int | None) -> list[sqlite3.Row]:
    where, args = ["1 = 1"], []
    if frm is not None:
        where.append("created_at >= ?")
        args.append(frm)
    if to is not None:
        where.append("created_at <= ?")
        args.append(to)
    sql = f"SELECT id, type, device_id, room, started_at, created_at, message FROM alerts WHERE {' AND '.join(where)} ORDER BY id"
    return conn.execute(sql, args).fetchall()


def load_episodes(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT device_id, active, last_end, open_since FROM episodes").fetchall()


def save_alerts(conn: sqlite3.Connection, alerts: list[dict], episodes: list[tuple], created_at: int) -> list[dict]:
    """새 경보와 구간 상태를 트랜잭션 하나로 저장하고, /alerts 응답 형식의 항목을 돌려준다."""
    items = []
    with conn:
        for a in alerts:
            cur = conn.execute(
                "INSERT INTO alerts (type, device_id, room, started_at, created_at, message) VALUES (?, ?, ?, ?, ?, ?)",
                (a["type"], a["device_id"], a["room"], a["started_at"], created_at, a["message"]),
            )
            items.append({"alert_id": f"a-{cur.lastrowid}", "type": a["type"], "device_id": a["device_id"],
                          "room": a["room"], "started_at": a["started_at"], "created_at": created_at,
                          "message": a["message"]})
        conn.executemany(
            """
            INSERT INTO episodes (device_id, active, last_end, open_since) VALUES (?, ?, ?, ?)
            ON CONFLICT (device_id) DO UPDATE SET
                active = excluded.active, last_end = excluded.last_end, open_since = excluded.open_since
            """,
            episodes,
        )
    return items


def save_command(conn: sqlite3.Connection, cmd_id: str, key: str | None, device_id: str, action: str,
                 result: str, state: str | None, created_at: int) -> None:
    with conn:
        conn.execute(
            "INSERT INTO commands (cmd_id, idem_key, device_id, action, result, state, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (cmd_id, key, device_id, action, result, state, created_at),
        )


def find_command(conn: sqlite3.Connection, device_id: str, key: str, since: int) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT cmd_id, action, result, state FROM commands
        WHERE device_id = ? AND idem_key = ? AND created_at >= ?
        ORDER BY created_at DESC LIMIT 1
        """,
        (device_id, key, since),
    ).fetchone()
