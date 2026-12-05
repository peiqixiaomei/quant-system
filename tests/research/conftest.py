"""Synthetic stock_daily fixtures; no network and no production database."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

COLUMNS = [
    "code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "volume",
    "amount",
    "pct_chg",
    "turnover",
    "adj_factor",
    "is_limit_up",
    "is_limit_down",
    "is_st",
    "as_of",
]


def make_panel(
    dates: pd.DatetimeIndex,
    codes: list[str],
    *,
    start: float = 10.0,
    drift: float = 0.0,
) -> pd.DataFrame:
    """Long-form panel with deterministic, distinct per-code paths."""
    rows = []
    for j, code in enumerate(codes):
        level = start + j
        for i, ts in enumerate(dates):
            close = level * (1.0 + drift * i) * (1.0 + 0.01 * j)
            rows.append(
                {
                    "code": code,
                    "trade_date": ts,
                    "open": close,
                    "high": close,
                    "low": close,
                    "close": close,
                    "pre_close": close,
                    "volume": 1_000_000,
                    "amount": close * 1_000_000,
                    "pct_chg": 0.0,
                    "turnover": 1.0 + 0.1 * (i % 5) + 0.01 * j,
                    "adj_factor": 1.0,
                    "is_limit_up": 0,
                    "is_limit_down": 0,
                    "is_st": 0,
                    "as_of": ts,
                }
            )
    return pd.DataFrame(rows, columns=COLUMNS)


def write_sqlite(path: Path, frame: pd.DataFrame) -> Path:
    con = sqlite3.connect(path)
    try:
        frame.to_sql("stock_daily", con, index=False, if_exists="replace")
    finally:
        con.close()
    return path


@pytest.fixture()
def business_dates() -> pd.DatetimeIndex:
    return pd.bdate_range("2024-01-01", periods=130)


@pytest.fixture()
def panel(business_dates: pd.DatetimeIndex) -> pd.DataFrame:
    codes = [f"{i:06d}.SZ" for i in range(1, 41)]
    return make_panel(business_dates, codes, drift=0.0005)


@pytest.fixture()
def snapshot(tmp_path: Path, panel: pd.DataFrame) -> Path:
    return write_sqlite(tmp_path / "snapshot.db", panel)


def numeric(values: np.ndarray) -> np.ndarray:
    return np.asarray(values, dtype=float)
