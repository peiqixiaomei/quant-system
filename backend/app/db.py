"""存储层：DuckDB 优先，不可用回退 SQLite。

- 目标库：`QUANT_DB`（默认 data/quant.duckdb）。
- 源库：`QUANT_SOURCE_DB`（默认 data/quant.db，SQLite）存在则只读 attach 并同步 stock_daily。
- 表结构：contracts/db-schema.sql，启动时 CREATE TABLE IF NOT EXISTS。
- 连接：threading.local，每线程一个。
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = ROOT / "contracts" / "db-schema.sql"

_QDB = os.environ.get("QUANT_DB", "")
# QUANT_DB 指向 .db/.sqlite 时视为源库；否则视为 DuckDB 目标库。
_QDB_IS_SQLITE = bool(_QDB) and Path(_QDB).suffix.lower() in (".db", ".sqlite", ".sqlite3")

TARGET = Path(_QDB) if (_QDB and not _QDB_IS_SQLITE) else ROOT / "data" / "quant.duckdb"
SOURCE_SQLITE = Path(
    os.environ.get("QUANT_SOURCE_DB")
    or (_QDB if _QDB_IS_SQLITE else str(ROOT / "data" / "quant.db"))
)

log = logging.getLogger("quant.db")

_local = threading.local()

BACKEND = "sqlite"      # duckdb | sqlite，init 后确定
DB_PATH = str(TARGET)
SOURCE = "seed"         # db | seed，init 后确定

# code, trade_date, open, high, low, close, pre_close, volume, amount,
# pct_chg, turnover, adj_factor, is_limit_up, is_limit_down, as_of
SEED_ROWS = [
    ("600000.SH", "2026-12-04", 8.00, 8.10, 7.90, 8.05, 7.80, 1000000, 40000000, 3.21, 1.1, 1.0, 0, 0, "2026-12-04 15:30:00"),
    ("600001.SH", "2026-12-04", 10.0, 10.0, 10.0, 10.0, 9.09, 2000000, 20000000, 10.01, 2.0, 1.0, 1, 0, "2026-12-04 15:30:00"),
    ("000001.SZ", "2026-12-04", 12.5, 12.6, 11.6, 11.7, 12.50, 3000000, 35000000, -6.40, 1.5, 1.0, 0, 0, "2026-12-04 15:30:00"),
    ("000002.SZ", "2026-12-04", 20.0, 20.1, 18.0, 18.0, 20.00, 1500000, 27000000, -10.00, 3.0, 1.0, 0, 1, "2026-12-04 15:30:00"),
    ("300001.SZ", "2026-12-04", 30.0, 30.5, 29.0, 29.2, 29.50, 800000, 23000000, -1.02, 0.9, 1.0, 0, 0, "2026-12-04 15:30:00"),
    ("300002.SZ", "2026-12-04", 15.0, 15.6, 15.0, 15.6, 15.00, 900000, 14000000, 4.00, 1.2, 1.0, 0, 0, "2026-12-04 15:30:00"),
    ("002001.SZ", "2026-12-04", 25.0, 25.2, 24.0, 24.1, 24.50, 700000, 17000000, -1.63, 0.8, 1.0, 0, 0, "2026-12-04 15:30:00"),
    ("688001.SH", "2026-12-04", 60.0, 62.0, 59.0, 61.5, 59.00, 600000, 36000000, 4.24, 2.2, 1.0, 0, 0, "2026-12-04 15:30:00"),
]

SEED_SQL = (
    "INSERT INTO stock_daily(code,trade_date,open,high,low,close,pre_close,volume,"
    "amount,pct_chg,turnover,adj_factor,is_limit_up,is_limit_down,as_of)"
    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
)

DAILY_COLS = ["code", "trade_date", "open", "high", "low", "close",
              "pre_close", "pct_chg", "volume", "amount"]

# DuckDB 的 REAL 是 float32，取数时统一转 DOUBLE，避免 -6.4 变 -6.400000095...
_NUMERIC = ("open", "high", "low", "close", "pre_close", "pct_chg", "volume",
            "amount", "turnover", "adj_factor")


def _statements() -> list[str]:
    raw = SCHEMA.read_text(encoding="utf-8")
    return [s.strip() for s in raw.split(";") if s.strip()]


def _duckdb_available() -> bool:
    try:
        import duckdb  # noqa: F401
        return True
    except Exception:
        return False


def _open():
    if BACKEND == "duckdb":
        import duckdb
        return duckdb.connect(DB_PATH)
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def get_conn():
    c = getattr(_local, "conn", None)
    if c is None:
        c = _open()
        _local.conn = c
    return c


def _rows(sql: str, args: tuple = ()) -> list[dict]:
    c = get_conn()
    cur = c.execute(sql, args)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _exec_init(conn):
    for stmt in _statements():
        conn.execute(stmt)
    if BACKEND == "sqlite":
        conn.commit()


def _seed(conn):
    conn.executemany(SEED_SQL, SEED_ROWS)
    if BACKEND == "sqlite":
        conn.commit()


def _sync_from_sqlite(conn) -> bool:
    """DuckDB 目标：attach 源 SQLite 并同步 stock_daily。返回是否成功且有数据。"""
    if not SOURCE_SQLITE.exists():
        return False
    try:
        conn.execute("INSTALL sqlite")
        conn.execute("LOAD sqlite")
        conn.execute(f"ATTACH '{SOURCE_SQLITE.as_posix()}' AS src (TYPE sqlite, READ_ONLY)")
        conn.execute(
            "INSERT INTO stock_daily SELECT code, CAST(trade_date AS DATE), open, high, low,"
            " close, pre_close, volume, amount, pct_chg, turnover, adj_factor,"
            " (is_limit_up <> 0), (is_limit_down <> 0), CAST(as_of AS TIMESTAMP)"
            " FROM src.stock_daily ON CONFLICT DO NOTHING"
        )
        conn.execute("DETACH src")
        return True
    except Exception as e:  # 源库损坏/扩展不可用 -> 走种子
        log.warning("同步源库失败，回退种子: %s", e)
        return False


def init() -> None:
    global BACKEND, DB_PATH, SOURCE

    TARGET.parent.mkdir(parents=True, exist_ok=True)
    if _duckdb_available():
        BACKEND = "duckdb"
        DB_PATH = str(TARGET)
    else:
        BACKEND = "sqlite"
        DB_PATH = str(SOURCE_SQLITE)
        log.warning("DuckDB 不可用，回退 SQLite: %s", DB_PATH)

    conn = _open()
    try:
        _exec_init(conn)
        count = conn.execute("SELECT COUNT(*) FROM stock_daily").fetchone()[0]
        synced = False
        if BACKEND == "duckdb" and count == 0:
            synced = _sync_from_sqlite(conn)
            count = conn.execute("SELECT COUNT(*) FROM stock_daily").fetchone()[0]
        if count == 0:
            _seed(conn)
            SOURCE = "seed"
        else:
            SOURCE = "db" if (synced or BACKEND == "sqlite") else "seed"
    finally:
        conn.close()

    log.info("backend=%s db=%s source=%s", BACKEND, DB_PATH, SOURCE)


def health() -> dict:
    n = get_conn().execute("SELECT COUNT(*) FROM stock_daily").fetchone()[0]
    return {"status": "ok", "db": DB_PATH, "backend": BACKEND,
            "stock_daily_rows": int(n), "source": SOURCE}


def _select_cols() -> str:
    if BACKEND == "duckdb":
        return ", ".join(
            f"CAST({c} AS DOUBLE) AS {c}" if c in _NUMERIC else c for c in DAILY_COLS
        )
    return ", ".join(DAILY_COLS)


def daily(code: str, start: str | None, end: str | None) -> list[dict]:
    sql = f"SELECT {_select_cols()} FROM stock_daily WHERE code=?"
    args: list = [code]
    if start:
        sql += " AND trade_date>=?"
        args.append(start)
    if end:
        sql += " AND trade_date<=?"
        args.append(end)
    sql += " ORDER BY trade_date"
    out = _rows(sql, tuple(args))
    for r in out:
        for k, v in r.items():
            if hasattr(v, "isoformat"):
                r[k] = v.isoformat()
    return out


def pct_chgs(date: str) -> list[float]:
    col = "CAST(pct_chg AS DOUBLE)" if BACKEND == "duckdb" else "pct_chg"
    out = _rows(
        f"SELECT {col} AS pct_chg FROM stock_daily"
        " WHERE trade_date=? AND pct_chg IS NOT NULL",
        (date,),
    )
    return [float(r["pct_chg"]) for r in out]
