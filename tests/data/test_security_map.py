"""item 74 方案③：换代码的下游映射去重。

覆盖三件事：
1. 映射表本身（双向、非映射原样返回）；
2. 行过滤（切换日前后各只保留一侧）；
3. 下游不双计（research / engine / alerts 三条加载路径）。
"""

from __future__ import annotations

import sqlite3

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
    rescale_factor,
    rescale_factors,
    valid_row_mask,
    valid_row_sql,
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


def test_valid_row_sql_agrees_with_scalar():
    """SQL 条件与 ``is_valid_row`` 必须逐行同判（signals/view.py 依赖它）。"""
    clause, params = valid_row_sql()
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE TABLE t (code TEXT, trade_date TEXT)")
        cases = [
            (OLD, "2025-02-14", True),
            (OLD, SWITCH, False),
            (NEW, "2025-02-14", False),
            (NEW, SWITCH, True),
            (NEW, "2026-12-04", True),
            ("600000.SH", SWITCH, True),
        ]
        conn.executemany("INSERT INTO t VALUES (?,?)", [(c, d) for c, d, _ in cases])
        got = {
            (c, d): bool(keep)
            for c, d, keep in conn.execute(
                f"SELECT code, trade_date, ({clause}) FROM t", params
            )
        }
    finally:
        conn.close()
    assert got == {(c, d): keep for c, d, keep in cases}
    assert got == {(c, d): is_valid_row(c, d) for c, d, _ in cases}


def test_vectorised_helpers_agree_with_scalar():
    codes = [OLD, NEW, NEW, OLD, "600000.SH"]
    dates = ["2025-02-14", "2025-02-14", SWITCH, SWITCH, SWITCH]
    mask = valid_row_mask(codes, dates)
    assert mask == [is_valid_row(c, d) for c, d in zip(codes, dates)]
    assert mask == [True, False, True, False, True]
    mapped, keep = remap_rows(codes, dates)
    assert mapped == [NEW, NEW, NEW, NEW, "600000.SH"]
    assert keep == mask
    assert canonical_symbols(codes) == [NEW, NEW, NEW, NEW, "600000.SH"]
    # 纯 Python 返回类型：读取层不依赖 numpy
    assert isinstance(mapped, list) and all(isinstance(c, str) for c in mapped)
    assert isinstance(keep, list) and all(isinstance(b, bool) for b in keep)
    assert isinstance(rescale_factors(codes, dates), list)


# --------------------------------------------------------------- 下游不双计
# 合成拼接：旧段（300114）adj=1.0、原始价 10.00；新段（302132）adj=0.986265、
# 原始价 10.00 -> 9.50（pct_chg=-5%）。两段复权基准不同，必须按 k=0.986265 重标。
K = 0.986265
OLD_CLOSE = 10.00
NEW_RAW_CLOSE = 9.50
NEW_CLOSE = NEW_RAW_CLOSE * K          # 9.3695175
NEW_PRE_CLOSE = OLD_CLOSE * K         # 9.86265（= 旧段末行重标后的 close）
NEW_PCT_CHG = NEW_RAW_CLOSE / OLD_CLOSE - 1.0   # -0.05


def _splice_panel() -> pd.DataFrame:
    """300114 到切换日前一天、302132 从切换日起，两段首尾相接。

    旧段 ``adj_factor=1.0``、新段起点 ``adj_factor=0.986265``，正是这次缺陷的
    数据形态。另加一只无关股票，验证映射不会误伤。
    """
    rows = []
    for ts in pd.to_datetime(["2020-09-30", "2025-02-14"]):
        rows.append({"code": OLD, "trade_date": ts, "open": OLD_CLOSE,
                     "high": OLD_CLOSE, "low": OLD_CLOSE, "close": OLD_CLOSE,
                     "pre_close": OLD_CLOSE, "volume": 1e6,
                     "amount": OLD_CLOSE * 1e6, "pct_chg": 0.0, "turnover": 1.0,
                     "adj_factor": 1.0, "is_st": 0.0})
    rows.append({"code": NEW, "trade_date": pd.Timestamp(SWITCH), "open": NEW_CLOSE,
                 "high": NEW_CLOSE, "low": NEW_CLOSE, "close": NEW_CLOSE,
                 "pre_close": NEW_PRE_CLOSE, "volume": 1e6,
                 "amount": NEW_CLOSE * 1e6, "pct_chg": NEW_PCT_CHG * 100,
                 "turnover": 1.0, "adj_factor": K, "is_st": 0.0})
    rows.append({"code": NEW, "trade_date": pd.Timestamp("2026-12-04"),
                 "open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0,
                 "pre_close": NEW_CLOSE, "volume": 1e6, "amount": 1e7,
                 "pct_chg": 0.0, "turnover": 1.0, "adj_factor": 1.0, "is_st": 0.0})
    rows.append({"code": "600000.SH", "trade_date": pd.Timestamp("2020-09-30"),
                 "open": 5.0, "high": 5.0, "low": 5.0, "close": 5.0,
                 "pre_close": 5.0, "volume": 1e6, "amount": 5e6, "pct_chg": 0.0,
                 "turnover": 1.0, "adj_factor": 1.0, "is_st": 0.0})
    rows.append({"code": "600000.SH", "trade_date": pd.Timestamp("2026-12-04"),
                 "open": 6.0, "high": 6.0, "low": 6.0, "close": 6.0,
                 "pre_close": 5.0, "volume": 1e6, "amount": 6e6, "pct_chg": 0.0,
                 "turnover": 1.0, "adj_factor": 1.0, "is_st": 0.0})
    return pd.DataFrame(rows)


def test_rescale_factor_only_old_segment_before_switch():
    assert rescale_factor(OLD, "2025-02-14") == pytest.approx(K)
    assert rescale_factor(OLD, "2020-09-30") == pytest.approx(K)
    assert rescale_factor(OLD, SWITCH) == 1.0
    assert rescale_factor(NEW, "2025-02-14") == 1.0  # 新代码镜像行本就被丢弃
    assert rescale_factor(NEW, SWITCH) == 1.0
    assert rescale_factor("600000.SH", "2020-09-30") == 1.0
    assert rescale_factors([OLD, OLD, NEW, "600000.SH"],
                           ["2025-02-14", SWITCH, SWITCH, SWITCH]) == [
        K, 1.0, 1.0, 1.0,
    ]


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
    # 旧段价格按 k 重标，新段不动：拼接点收益必须等于 pct_chg，而不是裸比。
    assert series.iloc[0] == pytest.approx(OLD_CLOSE * K)
    assert series.iloc[1] == pytest.approx(OLD_CLOSE * K)
    assert series.iloc[2] == pytest.approx(NEW_CLOSE)
    assert series.iloc[3] == pytest.approx(10.0)
    splice_return = series.iloc[2] / series.iloc[1] - 1.0
    assert splice_return == pytest.approx(NEW_PCT_CHG, abs=1e-12)
    # 若只改 code 不重标，会得到虚假的 -6.30%
    naive = NEW_CLOSE / OLD_CLOSE - 1.0
    assert abs(naive - NEW_PCT_CHG) > 0.01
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
    assert store.bar(NEW, "2025-02-14").close == pytest.approx(20.0 * K)
    assert store.bar(NEW, "2025-02-14").adj_factor == pytest.approx(K)


def test_engine_store_splice_is_qfq_continuous():
    """只改 code 不重标会让 validate_adj_factor 抛错、并造出虚假跳空。"""
    from engine.data import DataStore

    rows = [
        {"code": OLD, "trade_date": "2020-09-30", "open": OLD_CLOSE,
         "high": OLD_CLOSE, "low": OLD_CLOSE, "close": OLD_CLOSE,
         "pre_close": OLD_CLOSE, "volume": 1e6, "amount": OLD_CLOSE * 1e6,
         "pct_chg": 0.0, "turnover": 1.0, "adj_factor": 1.0,
         "is_limit_up": 0, "is_limit_down": 0, "as_of": "2020-09-30 15:30:00"},
        {"code": OLD, "trade_date": "2025-02-14", "open": OLD_CLOSE,
         "high": OLD_CLOSE, "low": OLD_CLOSE, "close": OLD_CLOSE,
         "pre_close": OLD_CLOSE, "volume": 1e6, "amount": OLD_CLOSE * 1e6,
         "pct_chg": 0.0, "turnover": 1.0, "adj_factor": 1.0,
         "is_limit_up": 0, "is_limit_down": 0, "as_of": "2025-02-14 15:30:00"},
        {"code": NEW, "trade_date": SWITCH, "open": NEW_CLOSE,
         "high": NEW_CLOSE, "low": NEW_CLOSE, "close": NEW_CLOSE,
         "pre_close": NEW_PRE_CLOSE, "volume": 1e6, "amount": NEW_CLOSE * 1e6,
         "pct_chg": NEW_PCT_CHG * 100, "turnover": 1.0, "adj_factor": K,
         "is_limit_up": 0, "is_limit_down": 0, "as_of": f"{SWITCH} 15:30:00"},
    ]
    store = DataStore.from_rows(rows)
    # 拼接点连续：pre_close == 前一日 close，且收益等于 pct_chg
    prev = store.bar(NEW, "2025-02-14")
    cur = store.bar(NEW, SWITCH)
    assert cur.pre_close == pytest.approx(prev.close)
    assert cur.close / prev.close - 1.0 == pytest.approx(NEW_PCT_CHG, abs=1e-12)
    # adj_factor 在拼接点单调不减（0.986265 -> 0.986265）
    assert cur.adj_factor >= prev.adj_factor - 1e-12
    # 三条校验全部通过（旧代码只改标签的话这里会抛「qfq 序列不连续」）
    store.validate_adj_factor(NEW)


def test_pool_study_load_returns_splice_is_continuous(tmp_path):
    """``research/pool_study.load_returns`` 直读 stock_daily，也必须接映射。"""
    from research.pool_study import load_returns

    frame = _splice_panel()
    path = tmp_path / "pool_splice.db"
    conn = sqlite3.connect(path)
    try:
        frame.to_sql("stock_daily", conn, index=False)
    finally:
        conn.close()

    wide, daily = load_returns(path)
    assert OLD not in wide.columns
    assert list(wide.columns).count(NEW) == 1
    series = wide[NEW].dropna()
    # 旧段重标、切换日新段不动：拼接收益 == pct_chg，不是裸比 -6.30%
    assert series.loc[pd.Timestamp("2025-02-14")] == pytest.approx(OLD_CLOSE * K)
    assert series.loc[pd.Timestamp(SWITCH)] == pytest.approx(NEW_CLOSE)
    splice_return = series.loc[pd.Timestamp(SWITCH)] / series.loc[
        pd.Timestamp("2025-02-14")] - 1.0
    assert splice_return == pytest.approx(NEW_PCT_CHG, abs=1e-12)
    # 302132 一条序列、每日一行
    assert daily.loc[NEW].index.nunique() == 4


def test_pool_study_splice_matches_real_switch_prices(tmp_path):
    """用 canonical 实测价：拼接日 close 收益必须是 -5.7772%，不是 -7.0714%。"""
    from research.pool_study import load_returns

    frame = pd.DataFrame([
        {"code": OLD, "trade_date": pd.Timestamp("2025-02-14"), "open": 71.89,
         "pre_close": 72.30, "close": 72.18, "is_st": 0},
        {"code": NEW, "trade_date": pd.Timestamp(SWITCH), "open": 72.9638847,
         "pre_close": 71.1886077, "close": 67.07588265, "is_st": 0},
    ])
    path = tmp_path / "real_splice.db"
    conn = sqlite3.connect(path)
    try:
        frame.to_sql("stock_daily", conn, index=False)
    finally:
        conn.close()

    wide, daily = load_returns(path)
    old_close = 72.18 * K
    new_close = 67.07588265
    assert daily.loc[(NEW, pd.Timestamp("2025-02-14")), "close"] == pytest.approx(old_close)
    assert daily.loc[(NEW, pd.Timestamp(SWITCH)), "close"] == pytest.approx(new_close)
    assert new_close / old_close - 1.0 == pytest.approx(-0.057772, abs=5e-7)
    # 不重标就是虚假的 -7.0714%
    assert new_close / 72.18 - 1.0 == pytest.approx(-0.070714, abs=5e-6)
    assert daily.loc[(NEW, pd.Timestamp(SWITCH)), "pre_close"] == pytest.approx(old_close)
    # open 面板同样只保留一条 302132 序列
    assert list(wide.columns) == [NEW]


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
    # 旧段价格与 adj_factor 乘 k 重标，新段不动
    old_bar = dataset.full_series(NEW)[0]
    assert old_bar.close == pytest.approx(20.0 * K)
    assert old_bar.adj_factor == pytest.approx(K)
    assert dataset.full_series(NEW)[1].close == pytest.approx(30.0)
