"""tests/engine 公共夹具：全部离线、确定性。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.calendar import TradingCalendar  # noqa: E402
from engine.data import DataStore  # noqa: E402


def make_bar(code: str, date: str, open_: float, close: float, pre_close: float,
             high: float | None = None, low: float | None = None,
             volume: float = 1_000_000, is_limit_up: bool = False,
             is_limit_down: bool = False, as_of: str | None = None) -> dict:
    return {
        "code": code, "trade_date": date, "open": open_, "close": close,
        "pre_close": pre_close, "high": high if high is not None else max(open_, close),
        "low": low if low is not None else min(open_, close),
        "volume": volume, "amount": volume * close, "pct_chg": None,
        "turnover": None, "adj_factor": 1.0,
        "is_limit_up": int(is_limit_up), "is_limit_down": int(is_limit_down),
        "as_of": as_of or f"{date} 15:30:00",
    }


DATES = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05",
         "2024-01-08", "2024-01-09", "2024-01-10", "2024-01-11"]


@pytest.fixture()
def bars() -> list[dict]:
    """两只股票 8 个交易日，价格线性上涨，便于手算。"""
    rows = []
    for i, d in enumerate(DATES):
        for code, base in (("600000.SH", 10.0), ("000001.SZ", 20.0)):
            prev = base + i * 0.1
            cur = base + (i + 1) * 0.1
            rows.append(make_bar(code, d, open_=cur, close=cur, pre_close=prev))
    return rows


@pytest.fixture()
def store(bars) -> DataStore:
    return DataStore.from_rows(bars)


@pytest.fixture()
def calendar(store) -> TradingCalendar:
    return TradingCalendar.from_dates(store.dates)
