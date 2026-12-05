"""采集器离线测试：代码归一化、板别阈值、AkShare 映射、限速/重试。"""
from __future__ import annotations

import pandas as pd
import pytest

from data.collectors import schema
from data.collectors.akshare_collector import AkShareCollector
from data.collectors.base import (
    BaseCollector,
    DatasetUnsupported,
    NotTradingDay,
    RateLimiter,
    with_retry,
)
from data.collectors.baostock_collector import BaostockCollector


# ---------------------------------------------------------------- 代码归一化
@pytest.mark.parametrize("raw,expected", [
    ("sh600000", "600000.SH"),
    ("600000.SH", "600000.SH"),
    ("sh.600000", "600000.SH"),
    ("sz.000001", "000001.SZ"),
    ("000001", "000001.SZ"),
    ("688981", "688981.SH"),
    ("300001", "300001.SZ"),
    ("920000", "920000.BJ"),
    ("bj920000", "920000.BJ"),
    ("430047", "430047.BJ"),
    (600000, "600000.SH"),
    ("600000.SS", "600000.SH"),
])
def test_normalize_code(raw, expected):
    assert schema.normalize_code(raw) == expected


@pytest.mark.parametrize("raw", [None, "", "abc", "12345", float("nan")])
def test_normalize_code_invalid(raw):
    assert schema.normalize_code(raw) is None


def test_board_and_limit_ratio():
    assert schema.board_of("688001.SH") == "star"
    assert schema.board_of("300001.SZ") == "chinext"
    assert schema.board_of("920000.BJ") == "bj"
    assert schema.board_of("600000.SH") == "main"
    assert schema.limit_ratio("600000.SH") == 10.0
    # 沪深主板 ST 同断点：不传日期按最新规则 10%，断点前 5%
    assert schema.limit_ratio("600000.SH", "*ST浦发") == 10.0
    assert schema.limit_ratio("600000.SH", "*ST浦发", trade_date="2026-07-03") == 5.0
    # 创业板 ST 仍按 20%
    assert schema.limit_ratio("300001.SZ", "*ST特锐") == 20.0
    assert schema.limit_ratio("920000.BJ") == 30.0


def test_limit_price_and_detection():
    # 10.00 * 1.1 = 11.00；10.00 * 0.9 = 9.00
    assert schema.limit_price(10.0, 10) == 11.0
    assert schema.is_at_limit(11.0, 10.0, 10, up=True)
    assert schema.is_at_limit(10.99, 10.0, 10, up=True) is False
    assert schema.is_at_limit(9.0, 10.0, 10, up=False)
    # 科创板 20%：10.00 -> 12.00
    assert schema.limit_price(10.0, 20) == 12.0
    # 回归：ST 误用 5% 阈值时，-8.6% 的收盘价不应被判成跌停
    # （曾用 close <= 跌停价 导致 97 行假跌停，实测真实跌停仅 ~57 只）
    assert schema.is_at_limit(7.39, 8.09, 5, up=False) is False
    assert schema.is_at_limit(2.48, 2.61, 5, up=False) is True   # 2.61*0.95=2.4795->2.48


@pytest.mark.parametrize("text,expected", [
    ("1.71亿", 171_000_000.0),
    ("-8861.90万", -88_619_000.0),
    ("5.29亿", 529_000_000.0),
    ("1.2万亿", 1.2e12),
    ("", None), ("—", None), ("--", None), (None, None),
])
def test_parse_amount_cn(text, expected):
    assert schema.parse_amount_cn(text) == expected


# ---------------------------------------------------------------- 限速/重试
def test_rate_limiter_enforces_interval():
    import time
    limiter = RateLimiter(min_interval=0.05)
    start = time.monotonic()
    for _ in range(3):
        limiter.wait()
    assert time.monotonic() - start >= 0.09


def test_with_retry_eventually_succeeds():
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise ConnectionError("boom")
        return "ok"

    assert with_retry(flaky, attempts=3, base_delay=0.0) == "ok"
    assert calls["n"] == 3


def test_with_retry_raises_after_attempts():
    def always_fail():
        raise ConnectionError("down")

    with pytest.raises(ConnectionError):
        with_retry(always_fail, attempts=2, base_delay=0.0)


# ---------------------------------------------------------------- 基类行为
class _Dummy(BaseCollector):
    name = "dummy"
    supported = frozenset({"stock_daily"})

    def _fetch(self, dataset, date):
        return pd.DataFrame([{
            "code": "600000.SH", "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0,
            "pre_close": 1.0, "volume": 1, "amount": 1.0, "pct_chg": 1.0,
            "turnover": None, "adj_factor": None, "is_limit_up": 0, "is_limit_down": 0,
        }])


def test_fetch_normalizes_date_and_columns():
    df = _Dummy().fetch("stock_daily", "20261204")
    assert df["trade_date"].tolist() == ["2026-12-04"]
    assert list(df.columns) == schema.DATASET_COLUMNS["stock_daily"]


def test_fetch_rejects_unsupported_dataset():
    with pytest.raises(DatasetUnsupported):
        _Dummy().fetch("fund_flow", "2026-12-04")


# ---------------------------------------------------------------- AkShare 映射
class _FakeAk:
    def __init__(self, **funcs):
        self.__dict__.update(funcs)


def _fake_collector(monkeypatch, **funcs):
    collector = AkShareCollector()
    monkeypatch.setattr(collector, "_ak", _FakeAk(**funcs))
    return collector


def test_akshare_stock_daily_from_spot(monkeypatch, raw_spot):
    collector = _fake_collector(monkeypatch, stock_zh_a_spot=lambda: raw_spot.copy())
    df = collector.fetch("stock_daily", "2026-12-04")
    # 停牌（成交量 0）被剔除
    assert "600001.SH" not in df["code"].tolist()
    assert set(df["code"]) == {"600000.SH", "000001.SZ", "000002.SZ", "920000.BJ"}
    # 缺失不补 0：turnover / adj_factor 全 NULL
    assert df["turnover"].isna().all()
    assert df["adj_factor"].isna().all()
    row = df[df["code"] == "000001.SZ"].iloc[0]
    assert row["close"] == pytest.approx(12.19)
    assert row["pre_close"] == pytest.approx(12.10)
    assert row["pct_chg"] == pytest.approx(0.744)


def test_akshare_limit_pool_merges_kinds(monkeypatch, raw_zt_pool, raw_zb_pool):
    collector = _fake_collector(
        monkeypatch,
        stock_zt_pool_em=lambda **kw: raw_zt_pool.copy(),
        stock_zt_pool_zbgc_em=lambda **kw: raw_zb_pool.copy(),
        stock_zt_pool_dtgc_em=lambda **kw: pd.DataFrame(),
    )
    df = collector.fetch("limit_up_pool", "2026-12-04")
    assert set(df["limit_type"]) == {"zt", "zb"}
    zt = df[df["limit_type"] == "zt"].iloc[0]
    assert zt["code"] == "000555.SZ"
    assert zt["board_count"] == 2
    assert zt["first_time"] == "09:25:00"
    zb = df[df["limit_type"] == "zb"].iloc[0]
    # 炸板池连板数从「涨停统计 2/1」解析
    assert zb["board_count"] == 1


def test_akshare_sector_daily_maps_codes(monkeypatch):
    summary = pd.DataFrame([
        [1, "白酒", 2.23, 357.94, 202.38, 21.02, 15, 4, 56.54, "金徽酒", 17.2, 9.97],
        [2, "银行", 0.40, 4864.11, 427.07, 18.66, 23, 16, 8.78, "中信银行", 9.57, 3.68],
    ], columns=["序号", "板块", "涨跌幅", "总成交量", "总成交额", "净流入", "上涨家数",
                "下跌家数", "均价", "领涨股", "领涨股-最新价", "领涨股-涨跌幅"])
    names = pd.DataFrame([["白酒", "881273"], ["银行", "881155"]], columns=["name", "code"])
    collector = _fake_collector(
        monkeypatch,
        stock_board_industry_summary_ths=lambda: summary.copy(),
        stock_board_industry_name_ths=lambda: names.copy(),
    )
    df = collector.fetch("sector_daily", "2026-12-04")
    assert df.set_index("sector_name").loc["白酒", "sector_code"] == "881273"
    assert df.set_index("sector_name").loc["白酒", "rank"] == 1
    # 亿元 -> 元
    assert df.set_index("sector_name").loc["白酒", "amount"] == pytest.approx(202.38e8)


def test_akshare_fund_flow_keeps_missing_tiers_null(monkeypatch):
    raw = pd.DataFrame([
        [1, 688709, "成都华微", 25.24, "20.02%", "9.70%", "1.71亿", "3.57亿", "-1.86亿", "5.29亿"],
    ], columns=["序号", "股票代码", "股票简称", "最新价", "涨跌幅", "换手率",
                "流入资金", "流出资金", "净额", "成交额"])
    collector = _fake_collector(monkeypatch, stock_fund_flow_individual=lambda **kw: raw.copy())
    df = collector.fetch("fund_flow", "2026-12-04")
    row = df.iloc[0]
    assert row["code"] == "688709.SH"
    assert row["main_net_inflow"] == pytest.approx(-1.86e8)
    assert pd.isna(row["super_large"]) and pd.isna(row["small"])


def test_akshare_fund_flow_zero_pads_int_codes(monkeypatch):
    raw = pd.DataFrame([
        [1, 1, "平安银行", 12.19, "0.74%", "0.79%", "1.0亿", "0.5亿", "5000万", "1.5亿"],
    ], columns=["序号", "股票代码", "股票简称", "最新价", "涨跌幅", "换手率",
                "流入资金", "流出资金", "净额", "成交额"])
    collector = _fake_collector(monkeypatch, stock_fund_flow_individual=lambda **kw: raw.copy())
    df = collector.fetch("fund_flow", "2026-12-04")
    assert df.iloc[0]["code"] == "000001.SZ"


def test_akshare_lhb_dedupes_seat_across_reasons(monkeypatch):
    summary = pd.DataFrame([["000066", "中国长城"]], columns=["代码", "名称"])
    detail = pd.DataFrame([
        [1, "机构专用", 1.0e8, 0.03, 1.0e5, 0.0, 9.99e7, "日涨幅偏离值达到7%的前5只证券"],
        [1, "机构专用", 2.0e7, 0.01, 0.0, 0.0, 2.0e7, "连续三个交易日涨幅偏离值累计达到20%"],
    ], columns=["序号", "交易营业部名称", "买入金额", "买入金额-占总成交比例",
                "卖出金额", "卖出金额-占总成交比例", "净额", "类型"])
    collector = _fake_collector(
        monkeypatch,
        stock_lhb_detail_em=lambda **kw: summary.copy(),
        stock_lhb_stock_detail_em=lambda **kw: detail.copy(),
    )
    df = collector.fetch("lhb_seat", "2026-12-04")
    # 同席位同方向合并为一行，金额相加
    assert len(df) == 2  # buy + sell
    buy = df[df["side"] == "buy"].iloc[0]
    assert buy["buy_amount"] == pytest.approx(1.2e8)


# ---------------------------------------------------------------- Baostock 映射
def test_baostock_daily_mapping(monkeypatch):
    collector = BaostockCollector()
    monkeypatch.setattr(collector, "is_trade_date", lambda d: True)
    monkeypatch.setattr(collector, "universe", lambda d: [("600000.SH", "浦发银行", False)])

    def fake_rows(factory, *, label):
        return [["2026-12-04", "sh.600000", "10.40", "10.44", "10.15", "10.41",
                 "10.35", "78101866", "804847062.61", "0.2345", "0.5797", "1", "0"]]

    monkeypatch.setattr(collector, "_rows", fake_rows)
    df = collector.fetch("stock_daily", "2026-12-04")
    row = df.iloc[0]
    assert row["code"] == "600000.SH"
    assert row["pre_close"] == pytest.approx(10.35)
    assert row["volume"] == 78101866
    assert row["turnover"] == pytest.approx(0.2345)
    assert row["adj_factor"] is None or pd.isna(row["adj_factor"])


def test_baostock_skips_suspended(monkeypatch):
    collector = BaostockCollector()
    monkeypatch.setattr(collector, "is_trade_date", lambda d: True)
    monkeypatch.setattr(collector, "universe", lambda d: [("600000.SH", "浦发银行", False)])

    def fake_rows(factory, *, label):
        return [["2026-12-04", "sh.600000", "10.40", "10.40", "10.40", "10.40",
                 "10.35", "0", "0", "0", "0", "0", "0"]]  # tradestatus=0 停牌

    monkeypatch.setattr(collector, "_rows", fake_rows)
    df = collector.fetch("stock_daily", "2026-12-04")
    assert df.empty


def test_baostock_universe_injection_skips_bj():
    collector = BaostockCollector(universe_codes=["600000.SH", "000001.SZ", "920000.BJ"])
    assert collector.universe("2026-12-04") == [
        ("600000.SH", None, False), ("000001.SZ", None, False),
    ]


def test_baostock_uses_isST_from_response_for_limit_ratio(monkeypatch):
    """注入股票池时没有 name，ST 判定必须走日线响应里的 isST 字段。"""
    collector = BaostockCollector(universe_codes=["600000.SH"])
    monkeypatch.setattr(collector, "is_trade_date", lambda d: True)
    # 主板 ST 2026-07-06 起涨停 10%：10.00 -> 11.00
    def fake_rows(factory, *, label):
        return [["2026-12-04", "sh.600000", "11.00", "11.00", "11.00", "11.00",
                 "10.00", "100", "1100", "1.0", "10.0", "1", "1"]]
    monkeypatch.setattr(collector, "_rows", fake_rows)
    row = collector.fetch("stock_daily", "2026-12-04").iloc[0]
    assert row["is_limit_up"] == 1


def test_baostock_non_trading_day(monkeypatch):
    collector = BaostockCollector()
    monkeypatch.setattr(collector, "is_trade_date", lambda d: False)
    with pytest.raises(NotTradingDay):
        collector.fetch("stock_daily", "2026-12-05")
