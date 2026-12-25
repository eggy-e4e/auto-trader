import json
import sqlite3
from pathlib import Path

from .config import DATA_DIR
from .util import utc_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS signal_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL, module TEXT NOT NULL, ref TEXT, action TEXT, reason TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS pm_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    placed_at TEXT NOT NULL,
    league TEXT NOT NULL,
    match_key TEXT NOT NULL,
    market_id TEXT NOT NULL,
    condition_id TEXT,
    token_id TEXT NOT NULL,
    question TEXT,
    outcome TEXT,
    price REAL NOT NULL,
    limit_price REAL NOT NULL,
    shares REAL NOT NULL,
    stake REAL NOT NULL,
    model_prob REAL NOT NULL,
    status TEXT NOT NULL,
    game_start TEXT,
    filled_at TEXT,
    close_prob REAL,
    clv REAL,
    settled_at TEXT,
    settle_price REAL,
    pnl REAL,
    rules_note TEXT
);
CREATE INDEX IF NOT EXISTS idx_pm_status ON pm_orders(status);
CREATE INDEX IF NOT EXISTS idx_pm_match ON pm_orders(match_key);
CREATE TABLE IF NOT EXISTS hl_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    coin TEXT NOT NULL,
    side TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    entry_price REAL NOT NULL,
    size REAL NOT NULL,
    leverage REAL NOT NULL,
    margin REAL NOT NULL,
    sl_price REAL NOT NULL,
    tp_price REAL NOT NULL,
    status TEXT NOT NULL,
    closed_at TEXT,
    exit_price REAL,
    fee_usd REAL DEFAULT 0,
    pnl REAL,
    close_reason TEXT
);
CREATE TABLE IF NOT EXISTS hl_ticks (
    ts INTEGER NOT NULL, coin TEXT NOT NULL, mid REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_hl_ticks_coin ON hl_ticks(coin, ts);
CREATE TABLE IF NOT EXISTS live_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT UNIQUE,
    placed_at TEXT NOT NULL,
    league TEXT NOT NULL,
    match_key TEXT NOT NULL,
    event_id TEXT,
    market_id TEXT NOT NULL,
    condition_id TEXT,
    token_id TEXT NOT NULL,
    question TEXT,
    outcome TEXT,
    price REAL NOT NULL,
    shares REAL NOT NULL,
    size_matched REAL DEFAULT 0,
    stake REAL NOT NULL,
    model_prob REAL NOT NULL,
    expiration INTEGER,
    status TEXT NOT NULL,
    game_start TEXT,
    last_sync_at TEXT,
    close_prob REAL,
    clv REAL,
    settled_at TEXT,
    settle_price REAL,
    pnl REAL,
    rules_note TEXT,
    note TEXT,
    sold_shares REAL DEFAULT 0,
    sale_proceeds REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_live_status ON live_orders(status);
CREATE TABLE IF NOT EXISTS live_sales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT UNIQUE NOT NULL,
    buy_row_id INTEGER NOT NULL,
    placed_at TEXT NOT NULL,
    token_id TEXT NOT NULL,
    market_id TEXT,
    question TEXT,
    price REAL NOT NULL,
    shares REAL NOT NULL,
    size_matched REAL DEFAULT 0,
    proceeds REAL DEFAULT 0,
    status TEXT NOT NULL,
    expiration INTEGER,
    game_start TEXT,
    last_sync_at TEXT,
    note TEXT
);
CREATE INDEX IF NOT EXISTS idx_live_sales_buy_row ON live_sales(buy_row_id);
CREATE INDEX IF NOT EXISTS idx_live_sales_status ON live_sales(status);
"""


def _migrate_live_schema(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(live_orders)").fetchall()}
    if "sold_shares" not in cols:
        conn.execute("ALTER TABLE live_orders ADD COLUMN sold_shares REAL DEFAULT 0")
    if "sale_proceeds" not in cols:
        conn.execute("ALTER TABLE live_orders ADD COLUMN sale_proceeds REAL DEFAULT 0")
    conn.commit()


def connect():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATA_DIR / "paper.sqlite", timeout=15.0)
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _migrate_live_schema(conn)
    return conn


def kv_get(conn, key, default=None):
    row = conn.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
    return row["v"] if row else default


def kv_set(conn, key, value):
    conn.execute("INSERT INTO kv(k, v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, str(value)))
    conn.commit()


def is_halted(conn, module):
    return kv_get(conn, f"{module}_halted", "0") == "1"


def set_halted(conn, module, reason):
    kv_set(conn, f"{module}_halted", "1")
    kv_set(conn, f"{module}_halt_reason", f"{utc_iso()}: {reason}")
    log_signal(conn, module, None, "HALT", reason, "")


def log_signal(conn, module, ref, action, reason, detail=""):
    conn.execute(
        "INSERT INTO signal_log(ts, module, ref, action, reason, detail) VALUES(?,?,?,?,?,?)",
        (utc_iso(), module, str(ref) if ref is not None else None, action, reason, detail if isinstance(detail, str) else json.dumps(detail)),
    )
    conn.commit()


def cleanup_signal_log(conn, keep_rows=20000):
    conn.execute(
        "DELETE FROM signal_log WHERE id < (SELECT COALESCE(MIN(id),0) FROM (SELECT id FROM signal_log ORDER BY id DESC LIMIT ?))",
        (keep_rows,),
    )
    conn.commit()
