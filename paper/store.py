"""业务库（SQLite）连接与契约建表。

业务库只放业务表（paper_* / backtest_run / signal_def），与行情库分离；建表语句
直接执行 `contracts/db-schema.sql`（只读引用，不私建表）。

路径优先级：`QUANT_BUSINESS_DB` > `QUANT_PAPER_DB` > `data/paper.db`。
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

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
    conn.commit()
    return conn
