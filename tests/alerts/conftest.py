"""tests/alerts 夹具：临时 SQLite 构造可控的 stock_daily。

字段与 contracts/db-schema.sql v0.3 对齐（含 is_st / turnover / adj_factor）。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCHEMA = """
CREATE TABLE stock_daily (
  code TEXT NOT NULL, trade_date TEXT NOT NULL,
  open REAL, high REAL, low REAL, close REAL, pre_close REAL,
  volume REAL, amount REAL, pct_chg REAL, turnover REAL, adj_factor REAL,
  is_st INTEGER, is_limit_up INTEGER, is_limit_down INTEGER,
  as_of TEXT NOT NULL,
  PRIMARY KEY (code, trade_date)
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
        close: float,
        pre_close: float | None = None,
        open_: float | None = None,
        high: float | None = None,
        low: float | None = None,
        volume: float = 1_000_000,
        turnover: float = 2.0,
        pct_chg: float | None = None,
        adj_factor: float = 1.0,
        is_st: int | None = 0,
    ) -> "Builder":
        pre = close if pre_close is None else pre_close
        if pct_chg is None:
            pct_chg = (close / pre - 1) * 100 if pre else 0.0
        o = pre if open_ is None else open_
        h = max(o, close) if high is None else high
        lo = min(o, close) if low is None else low
        # OR REPLACE：夹具先铺基准平盘，再用具体场景覆盖同日数据。
        self.conn.execute(
            "INSERT OR REPLACE INTO stock_daily "
            "(code, trade_date, open, high, low, close, pre_close,"
            " volume, amount, pct_chg, turnover, adj_factor, is_st, is_limit_up,"
            " is_limit_down, as_of) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                code, date, o, h, lo, close, pre, volume, volume * close, pct_chg,
                turnover, adj_factor, is_st, 0, 0, f"{date} 15:30:00",
            ),
        )
        return self

    def flat(self, code: str, dates: list[str], price: float = 10.0, **kw) -> "Builder":
        for d in dates:
            self.bar(code, d, price, pre_close=price, pct_chg=0.0, **kw)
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
    """30 个连续工作日（2025-01-01 起），字符串升序即交易日升序。"""
    import datetime as dt

    out: list[str] = []
    d = dt.date(2025, 1, 1)
    while len(out) < 30:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


@pytest.fixture
def dataset(make_db, dates):
    """一只基准股票 + 30 个交易日平盘；调用返回 (Dataset, dates, path)。"""
    from alerts.context import Dataset

    def _build(fn=None):
        def _fill(b: Builder) -> None:
            b.flat("600000.SH", dates, price=10.0)
            if fn is not None:
                fn(b)

        path = make_db(_fill)
        return Dataset.from_sqlite(path), dates, path

    return _build
