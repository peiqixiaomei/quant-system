"""新库 schema 引导。

契约真源是 contracts/db-schema.sql，本模块**只读取**它，绝不修改、绝不复制一份。
另外补两张迁移/增量共用的内部辅助表（不属于契约，仅供落地流程使用）：

  ingest_state  断点续跑 + 幂等水位（按表/键记录已完成单元与数据指纹）
  ingest_log    每次迁移/增量运行的审计流水（行数、耗时、口径版本）

约定：
  - 行情库文件默认 data/quant.db（SQLite WAL），由 --db 覆盖。
  - 业务表与行情表同库不同表，本模块只建契约里的全部表（executescript 全量建，IF NOT EXISTS）。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONTRACT_SCHEMA = ROOT / "contracts" / "db-schema.sql"
DEFAULT_DB = ROOT / "data" / "quant.db"

AUX_SCHEMA = """
CREATE TABLE IF NOT EXISTS ingest_state (
  scope      TEXT NOT NULL,   -- 表名，如 stock_daily
  unit       TEXT NOT NULL,   -- 断点单元：日期或 code 或 code|date
  status     TEXT NOT NULL,   -- done / partial
  rows       INTEGER NOT NULL DEFAULT 0,
  fingerprint TEXT,           -- 该单元内容指纹，二次运行据此跳过
  updated_at TIMESTAMP NOT NULL,
  PRIMARY KEY (scope, unit)
);

CREATE TABLE IF NOT EXISTS ingest_log (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id     TEXT NOT NULL,
  phase      TEXT NOT NULL,   -- migrate / ingest
  scope      TEXT NOT NULL,
  unit       TEXT,
  rows       INTEGER NOT NULL DEFAULT 0,
  skipped    INTEGER NOT NULL DEFAULT 0,
  detail     TEXT,
  started_at TIMESTAMP NOT NULL,
  finished_at TIMESTAMP NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ingest_log_run ON ingest_log(run_id);
"""


def connect(db_path: str | Path, readonly: bool = False) -> sqlite3.Connection:
    """打开新库。readonly=True 时用 mode=ro，避免误写。"""
    p = Path(db_path)
    if readonly:
        c = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
    else:
        p.parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(str(p))
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute("PRAGMA foreign_keys=ON")
    c.row_factory = sqlite3.Row
    return c


def ensure_schema(c: sqlite3.Connection) -> None:
    """按契约建表（IF NOT EXISTS），再建内部辅助表。"""
    c.executescript(CONTRACT_SCHEMA.read_text(encoding="utf-8"))
    c.executescript(AUX_SCHEMA)
    c.commit()


def table_columns(c: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in c.execute(f"PRAGMA table_info({table})")]


def has_table(c: sqlite3.Connection, table: str) -> bool:
    return c.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None
