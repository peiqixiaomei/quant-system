"""item 74 方案③：换代码的下游映射去重。

覆盖三件事：
1. 映射表本身（双向、非映射原样返回）；
2. 行过滤（切换日前后各只保留一侧）；
3. 下游不双计（research / engine / alerts 三条加载路径）。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from data.security_map import (
    SECURITY_CODE_CHANGES,
    alias_codes,
    canonical_symbol,
    canonical_symbols,
    is_valid_row,
    remap_rows,
    valid_row_mask,
)

OLD = "300114.SZ"
NEW = "302132.SZ"
SWITCH = "2025-02-17"


# --------------------------------------------------------------- 映射表
def test_code_change_table_is_the_verified_one():
    assert SECURITY_CODE_CHANGES == (
        {
            "from": OLD,
            "to": NEW,
            "switch_date": SWITCH,
            "reason": "换代码（中航电测→中航成飞），同一证券",
        },
    )


@pytest.mark.parametrize("code", [OLD, NEW])
def test_canonical_symbol_is_idempotent_both_ways(code):
    assert canonical_symbol(code) == NEW
    assert canonical_symbol(canonical_symbol(code)) == NEW


@pytest.mark.parametrize("code", ["600000.SH", "000001.SZ", "920000.BJ", "688981.SH"])
def test_canonical_symbol_passes_through_unknown_codes(code):
    assert canonical_symbol(code) == code


def test_alias_codes_covers_both_sides():
    assert alias_codes(NEW) == (NEW, OLD)
    assert alias_codes(OLD) == (OLD, NEW)
    assert alias_codes("600000.SH") == ("600000.SH",)


# --------------------------------------------------------------- 行过滤
@pytest.mark.parametrize(
    "date,expected",
    [
        ("2025-02-14", False),  # 切换前：302132 是 300114 的未复权镜像，丢弃
        ("2025-02-16", False),
        (SWITCH, True),         # 切换日：302132 自有数据，保留
        ("2025-02-18", True),
        ("2026-12-04", True),
    ],
)
def test_new_code_rows_valid_from_switch_date(date, expected):
    assert is_valid_row(NEW, date) is expected


@pytest.mark.parametrize(
    "date,expected",
    [
        ("2020-09-30", True),
        ("2025-02-14", True),
        (SWITCH, False),        # 切换日及之后旧代码不再有效
        ("2025-02-18", False),
    ],
)
def test_old_code_rows_valid_before_switch_date(date, expected):
    assert is_valid_row(OLD, date) is expected


def test_other_codes_are_always_valid():
    for date in ("2010-01-04", SWITCH, "2026-12-04"):
        assert is_valid_row("600000.SH", date) is True


def test_vectorised_helpers_agree_with_scalar():
    codes = [OLD, NEW, NEW, OLD, "600000.SH"]
    dates = ["2025-02-14", "2025-02-14", SWITCH, SWITCH, SWITCH]
    mask = valid_row_mask(codes, dates)
    assert mask.tolist() == [is_valid_row(c, d) for c, d in zip(codes, dates)]
    assert mask.tolist() == [True, False, True, False, True]
    mapped, keep = remap_rows(codes, dates)
    assert mapped.tolist() == [NEW, NEW, NEW, NEW, "600000.SH"]
    assert keep.tolist() == mask.tolist()
    assert canonical_symbols(codes).tolist() == [NEW, NEW, NEW, NEW, "600000.SH"]
    assert np.asarray(mapped).dtype == object


# --------------------------------------------------------------- 下游不双计
def _splice_panel() -> pd.DataFrame:
    """300114 到切换日前一天、302132 从切换日起，两段首尾相接。

    另加一只无关股票，验证映射不会误伤。
    """
    old_dates = pd.to_datetime(["2020-09-30", "2025-02-14"])
    new_dates = pd.to_datetime([SWITCH, "2026-12-04"])
    rows = []
    for ts, close in zip(old_dates, [10.0, 20.0]):
        rows.append({"code": OLD, "trade_date": ts, "close": close, "volume": 1e6,
                     "is_st": 0.0, "adj_factor": 1.0})
    for ts, close in zip(new_dates, [30.0, 40.0]):
        rows.append({"code": NEW, "trade_date": ts, "close": close, "volume": 1e6,
                     "is_st": 0.0, "adj_factor": 1.0})
    rows.append({"code": "600000.SH", "trade_date": pd.Timestamp("2020-09-30"),
                 "close": 5.0, "volume": 1e6, "is_st": 0.0, "adj_factor": 1.0})
    rows.append({"code": "600000.SH", "trade_date": pd.Timestamp("2026-12-04"),
                 "close": 6.0, "volume": 1e6, "is_st": 0.0, "adj_factor": 1.0})
    return pd.DataFrame(rows)


def test_research_market_data_does_not_double_count():
    from research.data import MarketData

    raw = _splice_panel()
    assert raw["code"].nunique() == 3
    market = MarketData(raw)
    assert len(market.codes) == 2
    assert NEW in market.codes and OLD not in market.codes
    series = market.wide("close")[NEW].dropna()
    # 一条连续序列：历史来自 300114，切换日起来自 302132
    assert list(series.index) == list(pd.to_datetime(
        ["2020-09-30", "2025-02-14", SWITCH, "2026-12-04"]
    ))
    assert list(series.values) == [10.0, 20.0, 30.0, 40.0]
    assert market.frame.loc[market.frame["code"] == NEW, "trade_date"].nunique() == 4


def test_research_from_sqlite_pulls_alias_rows(tmp_path):
    from research.data import FIELDS, MarketData
    from tests.research.conftest import write_sqlite

    frame = _splice_panel()
    for field in FIELDS:
        if field not in frame.columns:
            frame[field] = np.nan
    path = write_sqlite(tmp_path / "splice.db", frame[["code", "trade_date", *FIELDS]])
    only_new = MarketData.from_sqlite(path, codes=[NEW])
    assert list(only_new.codes) == [NEW]
    assert only_new.frame["trade_date"].min() == pd.Timestamp("2020-09-30")
    only_old = MarketData.from_sqlite(path, codes=[OLD])
    assert list(only_old.codes) == [NEW]


def test_engine_store_does_not_double_count():
    from engine.data import DataStore

    rows = [
        {"code": code, "trade_date": date, "open": close, "close": close,
         "pre_close": close, "high": close, "low": close, "volume": 1e6,
         "amount": close * 1e6, "pct_chg": None, "turnover": None,
         "adj_factor": 1.0, "is_limit_up": 0, "is_limit_down": 0,
         "as_of": f"{date} 15:30:00"}
        for code, date, close in [
            (OLD, "2025-02-14", 20.0),
            (NEW, SWITCH, 30.0),
            (NEW, "2026-12-04", 40.0),
            ("600000.SH", "2025-02-14", 5.0),
        ]
    ]
    store = DataStore.from_rows(rows)
    assert store.codes() == [NEW, "600000.SH"]
    assert [b.trade_date for b in
            (store.bar(NEW, d) for d in store.dates_by_code[NEW])] == [
        "2025-02-14", SWITCH, "2026-12-04",
    ]
    # 302132 在切换日之前既有值又只有一个来源：行全部记在新代码下
    assert store.bar(OLD, "2025-02-14") is None
    assert store.bar(NEW, "2025-02-14").close == 20.0


def test_alerts_dataset_does_not_double_count():
    from alerts.context import Bar, Dataset

    def bar(code: str, date: str, close: float) -> Bar:
        return Bar(code=code, trade_date=date, open=close, high=close,
                   low=close, close=close, pre_close=close, volume=1e6,
                   amount=close * 1e6, pct_chg=None, turnover=None,
                   adj_factor=1.0, is_st=False, is_limit_up=False,
                   is_limit_down=False)

    dataset = Dataset(
        [bar(OLD, "2025-02-14", 20.0), bar(NEW, SWITCH, 30.0),
         bar("600000.SH", "2025-02-14", 5.0)],
        ["2025-02-14", SWITCH],
    )
    assert dataset.all_codes() == [NEW, "600000.SH"]
    assert [b.trade_date for b in dataset.full_series(NEW)] == ["2025-02-14", SWITCH]
    assert dataset.full_series(OLD) == []
