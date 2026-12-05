"""tests/jobs 夹具：合成 canonical 库 + 隔离的业务/预警/报告库。"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "backend"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

TRADE_DATE = "2024-01-04"


def _make_source(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE stock_daily (
          code TEXT, trade_date TEXT, open REAL, high REAL, low REAL, close REAL,
          pre_close REAL, volume INTEGER, amount REAL, pct_chg REAL, turnover REAL,
          adj_factor REAL, is_limit_up INTEGER, is_limit_down INTEGER,
          is_st INTEGER, as_of TEXT NOT NULL,
          PRIMARY KEY (code, trade_date)
        );
        CREATE TABLE limit_up_pool (
          code TEXT, trade_date TEXT, limit_type TEXT, board_count INTEGER,
          first_time TEXT, last_time TEXT, as_of TEXT NOT NULL,
          PRIMARY KEY (code, trade_date)
        );
        CREATE TABLE stock_meta (
          code TEXT PRIMARY KEY, name TEXT, is_st INTEGER, board TEXT,
          as_of TEXT NOT NULL
        );
        CREATE TABLE stock_industry (
          code TEXT PRIMARY KEY, sector_code TEXT NOT NULL, sector_name TEXT,
          as_of TEXT NOT NULL
        );
        """
    )
    days = ("2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05")
    bars = []
    for day in days:
        # 600000.SH 在 2024-01-04 由非 ST 变为 ST，触发 st_designation 预警。
        is_st = 1 if day in ("2024-01-04", "2024-01-05") else 0
        bars.append(
            ("600000.SH", day, 10.0, 10.2, 9.9, 10.1, 9.8, 1000, 10000.0,
             1.0, 1.0, 1.0, 0, 0, is_st, f"{day} 15:30:00")
        )
        bars.append(
            ("000001.SZ", day, 12.0, 12.2, 11.9, 12.1, 12.0, 900, 10800.0,
             0.5, 1.0, 1.0, 0, 0, 0, f"{day} 15:30:00")
        )
    conn.executemany(
        "INSERT INTO stock_daily VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", bars
    )
    conn.executemany(
        "INSERT INTO limit_up_pool VALUES(?,?,?,?,?,?,?)",
        [("600000.SH", day, "up", 1, "09:35", "09:35", f"{day} 15:30:00")
         for day in days],
    )
    conn.commit()
    conn.close()


@pytest.fixture()
def env_dirs(tmp_path, monkeypatch):
    source = tmp_path / "src.db"
    _make_source(source)
    business = tmp_path / "paper.db"
    alerts = tmp_path / "alerts.sqlite"
    reports = tmp_path / "reports.sqlite"
    monkeypatch.setenv("QUANT_SOURCE_DB", str(source))
    monkeypatch.setenv("QUANT_BUSINESS_DB", str(business))
    monkeypatch.setenv("QUANT_ALERTS_DB", str(alerts))
    monkeypatch.setenv("QUANT_REPORTS_DB", str(reports))
    monkeypatch.delenv("QUANT_AUX_DB", raising=False)
    return {
        "source": source,
        "business": business,
        "alerts": alerts,
        "reports": reports,
        "trade_date": TRADE_DATE,
    }


def table_count(path: Path, table: str, where: str = "", args: tuple = ()) -> int:
    if not path.is_file():
        return 0
    conn = sqlite3.connect(path)
    try:
        has = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if has is None:
            return 0
        sql = f"SELECT COUNT(*) FROM {table}"
        if where:
            sql += f" WHERE {where}"
        return int(conn.execute(sql, args).fetchone()[0])
    finally:
        conn.close()


def batch_rows(business: Path, trade_date: str) -> dict[str, dict]:
    if not business.is_file():
        return {}
    conn = sqlite3.connect(business)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT * FROM batch_run WHERE trade_date=?", (trade_date,)
        ).fetchall()
        return {str(r["kind"]): dict(r) for r in rows}
    finally:
        conn.close()
