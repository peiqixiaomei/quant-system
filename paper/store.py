"""业务库（SQLite）连接与契约建表。

业务库只放业务表（paper_* / backtest_run / signal_def），与行情库分离；建表语句
直接执行 `contracts/db-schema.sql`（只读引用，不私建表）。

路径优先级：`QUANT_BUSINESS_DB` > `QUANT_PAPER_DB` > `data/paper.db`。

旧库（paper_order 只有 trade_date 一列）在 connect 时自动执行
`paper.migrations.migrate_order_dates`，重建为 order_date / fill_date 两列；
迁移 DDL 与 `contracts/db-schema.sql` 的新列结构一致。
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from paper.migrations import migrate_order_dates

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "contracts" / "db-schema.sql"
DEFAULT_PATH = ROOT / "data" / "paper.db"


def default_path() -> Path:
    raw = os.environ.get("QUANT_BUSINESS_DB") or os.environ.get("QUANT_PAPER_DB")
    return Path(raw) if raw else DEFAULT_PATH


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    """打开业务库并幂等建表。调用方负责关闭。"""
    p = Path(path) if path is not None else default_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    if not migrate_order_dates(conn):
        _ensure_order_dates(conn)
    conn.commit()
    return conn


def _ensure_order_dates(conn: sqlite3.Connection) -> None:
    """旧库建表后补 order_date / fill_date（DDL 随契约 v0.5 落地后仍幂等）。"""
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(paper_order)")}
    if "order_date" not in cols:
        conn.execute("ALTER TABLE paper_order ADD COLUMN order_date DATE")
    if "fill_date" not in cols:
        conn.execute("ALTER TABLE paper_order ADD COLUMN fill_date DATE")
