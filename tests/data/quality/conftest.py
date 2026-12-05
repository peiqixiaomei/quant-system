"""质量巡检测试夹具：全部用构造的小库，不联网、不读真实库。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from data.pipeline.landing import ensure_schema

BASE_AS_OF = "2026-12-04 15:30:00"


def make_con(tmp_path: Path, name: str = "audit.db") -> sqlite3.Connection:
    con = sqlite3.connect(str(tmp_path / name))
    con.row_factory = sqlite3.Row
    ensure_schema(con)
    return con


def insert_rows(con: sqlite3.Connection, rows: list[dict], table: str = "stock_daily") -> None:
    """直接 INSERT 契约表，允许写空串/异常值（用于构造不合规数据）。"""
    for row in rows:
        data = dict(row)
        data.setdefault("as_of", BASE_AS_OF)
        cols = ", ".join(data.keys())
        marks = ", ".join("?" for _ in data)
        con.execute(f"INSERT INTO {table}({cols}) VALUES ({marks})", list(data.values()))
    con.commit()


def stock_row(code="000001.SZ", trade_date="2026-12-04", close=10.0, pre_close=9.8,
               open_=9.9, high=10.1, low=9.7, volume=1_000_000, amount=None,
               pct_chg=None, adj_factor=1.0, is_st=0, is_limit_up=0, is_limit_down=0,
               turnover=1.0, as_of=BASE_AS_OF) -> dict:
    """构造一条合规日线。amount 默认按均价=收盘价推算。"""
    if amount is None:
        amount = round(close * volume, 2)
    if pct_chg is None:
        pct_chg = round((close / pre_close - 1) * 100, 4)
    return {
        "code": code, "trade_date": trade_date,
        "open": open_, "high": high, "low": low, "close": close,
        "pre_close": pre_close, "volume": volume, "amount": amount,
        "pct_chg": pct_chg, "turnover": turnover, "adj_factor": adj_factor,
        "is_limit_up": is_limit_up, "is_limit_down": is_limit_down,
        "is_st": is_st, "as_of": as_of,
    }


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "audit.db"
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    ensure_schema(con)
    con.close()
    return path


@pytest.fixture()
def con(tmp_path: Path):
    conn = make_con(tmp_path)
    yield conn
    conn.close()
