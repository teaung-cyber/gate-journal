import json
import sqlite3
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS positions (
    id            TEXT PRIMARY KEY,
    contract      TEXT NOT NULL,
    side          TEXT NOT NULL,          -- long / short
    open_time     INTEGER NOT NULL,       -- unix sec
    close_time    INTEGER NOT NULL,
    entry_price   REAL,
    exit_price    REAL,
    max_size      REAL,                   -- 계약 수
    multiplier    REAL,                   -- 1계약당 코인 수
    pnl           REAL,                   -- 순손익(수수료/펀딩 포함)
    pnl_pnl       REAL,
    pnl_fee       REAL,
    pnl_fund      REAL,
    raw           TEXT
);
CREATE INDEX IF NOT EXISTS idx_pos_close ON positions(close_time);

CREATE TABLE IF NOT EXISTS fills (
    position_id TEXT NOT NULL,
    t           REAL NOT NULL,
    size        REAL NOT NULL,            -- +매수 / -매도
    price       REAL NOT NULL,
    PRIMARY KEY (position_id, t, size, price)
);

CREATE TABLE IF NOT EXISTS candles (
    position_id TEXT NOT NULL,
    interval    TEXT NOT NULL,            -- 7d / 1d / 15m
    data        TEXT NOT NULL,            -- JSON 배열 (진입 당시 차트 스냅샷)
    PRIMARY KEY (position_id, interval)
);

CREATE TABLE IF NOT EXISTS journals (
    position_id TEXT PRIMARY KEY,
    reason      TEXT DEFAULT '',          -- 진입 근거
    setup       TEXT DEFAULT '',          -- 셋업 종류
    plan        TEXT DEFAULT '',          -- 손절/익절 계획
    emotion     TEXT DEFAULT '',
    reflection  TEXT DEFAULT '',          -- 복기 (잘한 점/실수)
    tags        TEXT DEFAULT '',
    rating      INTEGER DEFAULT 0,
    updated_at  INTEGER
);

CREATE TABLE IF NOT EXISTS reviews (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    position_id TEXT NOT NULL,
    content     TEXT NOT NULL,
    model       TEXT,
    created_at  INTEGER
);

CREATE TABLE IF NOT EXISTS daily_balance (
    day         TEXT PRIMARY KEY,         -- YYYY-MM-DD (로컬 시간대)
    start_balance REAL                    -- 그날 시작 시점 선물 계정 잔고
);

CREATE TABLE IF NOT EXISTS protect (     -- 게이트에 걸어 둔 손절/익절 (가격 조건 주문에서 찾음)
    position_id TEXT PRIMARY KEY,
    sl          REAL,
    tp          REAL,
    sl_hit      INTEGER DEFAULT 0,        -- 손절 주문이 체결돼서 청산됨
    tp_hit      INTEGER DEFAULT 0,
    detail      TEXT                      -- JSON: 손절/익절 변경 기록
);

CREATE TABLE IF NOT EXISTS coach_reports (  -- Claude 코칭 리포트
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at    INTEGER,
    scope         TEXT,      -- '' = 모두, 아니면 매매자 이름
    days          INTEGER,
    content       TEXT NOT NULL,
    model         TEXT,
    input_tokens  INTEGER,
    output_tokens INTEGER,
    cost_usd      REAL
);

CREATE TABLE IF NOT EXISTS acct_balance (  -- 계정별 하루 시작/끝 잔고 (수익률 계산용)
    account       TEXT NOT NULL,
    day           TEXT NOT NULL,
    start_balance REAL,
    end_balance   REAL,
    PRIMARY KEY (account, day)
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


def connect() -> sqlite3.Connection:
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn) -> None:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(reviews)")}
    for col, typ in [("input_tokens", "INTEGER"), ("output_tokens", "INTEGER"), ("cost_usd", "REAL")]:
        if col not in cols:
            conn.execute(f"ALTER TABLE reviews ADD COLUMN {col} {typ}")
    jcols = {r["name"] for r in conn.execute("PRAGMA table_info(journals)")}
    for col in ("sl_price", "tp_price"):  # 내가 정한 손절/익절가 (게이트 주문이 없을 때)
        if col not in jcols:
            conn.execute(f"ALTER TABLE journals ADD COLUMN {col} REAL")
    pcols = {r["name"] for r in conn.execute("PRAGMA table_info(positions)")}
    if "account" not in pcols:  # 어느 게이트 계정 ('' = 메인)
        conn.execute("ALTER TABLE positions ADD COLUMN account TEXT DEFAULT ''")
    if "trader" not in jcols:
        conn.execute("ALTER TABLE journals ADD COLUMN trader TEXT DEFAULT ''")  # 형 / 동생 ...


@contextmanager
def session():
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def get_setting(conn, key: str, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def set_setting(conn, key: str, value) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(value, ensure_ascii=False)),
    )
