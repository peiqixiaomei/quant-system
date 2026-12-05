"""tests/paper 公共夹具：内存业务库 + 构造的小行情集（不碰真实库）。"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.data import DataStore  # noqa: E402
from paper.broker import Broker  # noqa: E402
from paper.ledger import Ledger  # noqa: E402
from paper.migrations import migrate_order_dates  # noqa: E402
from paper.store import SCHEMA  # noqa: E402


def make_bar(code: str, date: str, open_: float, close: float, pre_close: float,
             volume: float = 1_000_000, is_limit_up: bool = False,
             is_limit_down: bool = False) -> dict:
    return {
        "code": code, "trade_date": date, "open": open_, "close": close,
        "pre_close": pre_close, "high": max(open_, close), "low": min(open_, close),
        "volume": volume, "amount": volume * close, "pct_chg": None,
        "turnover": None, "adj_factor": 1.0,
        "is_limit_up": int(is_limit_up), "is_limit_down": int(is_limit_down),
        "as_of": f"{date} 15:30:00",
    }


DATES = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08"]


@pytest.fixture()
def bars() -> list[dict]:
    """600000.SH 五个交易日，开盘/收盘已知，便于手算。

    date         open   close  pre_close
    2024-01-02   10.00  10.20  9.90
    2024-01-03   10.30  10.50  10.20
    2024-01-04   10.60  10.40  10.50
    2024-01-05   10.20  10.30  10.40
    2024-01-08   10.50  10.60  10.30
    """
    spec = [
        ("2024-01-02", 10.00, 10.20, 9.90),
        ("2024-01-03", 10.30, 10.50, 10.20),
        ("2024-01-04", 10.60, 10.40, 10.50),
        ("2024-01-05", 10.20, 10.30, 10.40),
        ("2024-01-08", 10.50, 10.60, 10.30),
    ]
    return [make_bar("600000.SH", d, o, c, p) for d, o, c, p in spec]


@pytest.fixture()
def store(bars) -> DataStore:
    return DataStore.from_rows(bars)


@pytest.fixture()
def conn() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA.read_text(encoding="utf-8"))
    migrate_order_dates(c)
    yield c
    c.close()


@pytest.fixture()
def ledger(conn) -> Ledger:
    return Ledger(conn)


@pytest.fixture()
def broker(ledger) -> Broker:
    from engine.matcher import FeeModel, Matcher
    return Broker(ledger, Matcher(fees=FeeModel(), slippage_bps=0.0))
