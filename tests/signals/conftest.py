"""信号测试夹具：在临时 SQLite 里构造可控的 stock_daily / limit_up_pool。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

SCHEMA = """
CREATE TABLE stock_daily (
  code TEXT NOT NULL, trade_date DATE NOT NULL,
  open REAL, high REAL, low REAL, close REAL, pre_close REAL,
  volume BIGINT, amount REAL, pct_chg REAL, turnover REAL, adj_factor REAL,
  is_limit_up BOOLEAN, is_limit_down BOOLEAN, is_st BOOLEAN,
  as_of TIMESTAMP NOT NULL,
  PRIMARY KEY (code, trade_date)
);
CREATE TABLE limit_up_pool (
  code TEXT NOT NULL, trade_date DATE NOT NULL,
  limit_type TEXT, board_count INTEGER, first_time TEXT, last_time TEXT,
  as_of TIMESTAMP NOT NULL, PRIMARY KEY (code, trade_date)
);
"""


class Builder:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.executescript(SCHEMA)

    def bar(
        self,
        code: str,
        date: str,
        open_: float,
        close: float,
        high: float | None = None,
        low: float | None = None,
        volume: float = 1000,
        pre_close: float | None = None,
        pct_chg: float | None = None,
        turnover: float | None = None,
        is_limit_down: int = 0,
        is_st: int | None = None,
    ) -> "Builder":
        if pct_chg is None and pre_close:
            pct_chg = (close / pre_close - 1) * 100
        self.conn.execute(
            "INSERT INTO stock_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                code, date, open_, high if high is not None else max(open_, close),
                low if low is not None else min(open_, close), close, pre_close,
                volume, None, pct_chg, turnover, None, 0, is_limit_down, is_st,
                f"{date} 15:30:00",
            ),
        )
        return self

    def flat_days(
        self,
        code: str,
        dates: list[str],
        price: float = 10.0,
        volume: float = 1000,
        turnover: float | None = None,
    ) -> "Builder":
        for d in dates:
            self.bar(code, d, price, price, price, price, volume,
                     pre_close=price, pct_chg=0.0, turnover=turnover)
        return self

    def limit_up(self, code: str, date: str, board: int) -> "Builder":
        self.conn.execute(
            "INSERT INTO limit_up_pool VALUES (?,?,?,?,?,?,?)",
            (code, date, "up", board, None, None, f"{date} 15:30:00"),
        )
        return self

    def commit(self) -> Path:
        self.conn.commit()
        self.conn.close()
        return self.path


@pytest.fixture
def make_db(tmp_path):
    counter = {"n": 0}

    def _make(fn) -> Path:
        counter["n"] += 1
        b = Builder(tmp_path / f"market_{counter['n']}.db")
        fn(b)
        return b.commit()

    return _make


@pytest.fixture
def dates():
    """生成 150 个连续交易日（2025-01-01 起，跳过周末近似即可，日期字符串升序）。"""
    import datetime as dt

    out = []
    d = dt.date(2025, 1, 1)
    while len(out) < 150:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out
