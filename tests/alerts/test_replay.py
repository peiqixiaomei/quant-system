"""回放统计口径：超额 = 个股收益 − 同期全市场均值；t 值与胜率。"""
from __future__ import annotations


import pytest

from alerts.replay import ForwardReturns, _horizon_stats, format_markdown, frequency_table, replay
from alerts.engine import run_range

BASE = "600000.SH"


def test_forward_returns_use_adj_factor(dataset, dates):
    def fill(b):
        # 基准 10 元平盘；600001 从 10 涨到 11，同时 adj_factor 由 1 变 0.5（除权）
        b.flat(BASE, dates[:10], price=10.0)
        b.bar("600001.SH", dates[0], close=10.0, pre_close=10.0, adj_factor=1.0)
        b.bar("600001.SH", dates[1], close=11.0, pre_close=10.0, adj_factor=0.5)

    ds, dates, _ = dataset(fill)
    fwd = ForwardReturns(ds)
    # 复权收益 = 11*0.5 / (10*1.0) - 1 = -45%
    assert fwd.stock("600001.SH", dates[0], 1) == pytest.approx(-0.45)
    assert fwd.market(dates[0], 1) == pytest.approx((-0.45 + 0.0) / 2)


def test_horizon_stats_excess_and_t():
    pairs = [(0.10, 0.02), (0.06, 0.02), (0.08, 0.02), (0.04, 0.02)]
    hs = _horizon_stats(pairs)
    assert hs.n == 4
    assert hs.abs_mean == pytest.approx(0.07)
    assert hs.excess_mean == pytest.approx(0.05)
    # 超额样本 [0.08,0.04,0.06,0.02]，std=0.02582，se=0.01291
    assert hs.excess_se == pytest.approx(0.0258198889 / 2, rel=1e-6)
    assert hs.t == pytest.approx(0.05 / (0.0258198889 / 2), rel=1e-6)
    assert hs.win_abs == 1.0
    assert hs.win_excess == 1.0


def test_horizon_stats_single_sample_has_zero_se():
    hs = _horizon_stats([(0.01, 0.0)])
    assert hs.n == 1 and hs.excess_se == 0.0 and hs.t == 0.0


def test_replay_market_rule_compares_to_unconditional_mean(dataset, dates):
    def fill(b):
        # 20 天基线：1 家跌停；第 21 天 12 家跌停
        b.flat(BASE, dates, price=10.0)
        for i, d in enumerate(dates):
            b.bar("600100.SH", d, close=9.0, pre_close=10.0, low=9.0)
            if i >= 21:
                for k in range(11):
                    b.bar(f"6002{k:02d}.SH", d, close=9.0, pre_close=10.0, low=9.0)

    ds, _, _ = dataset(fill)
    days, table = replay(ds, dates[15], dates[22], rule_ids=["limit_down_surge"])
    rows = {r["rule_id"]: r for r in table}
    assert rows["limit_down_surge"]["scope"] == "market"
    assert rows["limit_down_surge"]["hits"] >= 1


def test_frequency_table_flags_every_day_rules(dataset, dates):
    def fill(b):
        b.flat(BASE, dates[:21], price=10.0, turnover=2.0)
        b.bar(BASE, dates[21], close=10.0, pre_close=10.0, pct_chg=0.0, turnover=16.0)

    ds, _, _ = dataset(fill)
    days = run_range(ds, dates[20], dates[22])
    freq = {f["rule_id"]: f for f in frequency_table(days)}
    assert freq["abnormal_turnover"]["active_days"] == 1
    assert freq["abnormal_turnover"]["every_day"] is False
    assert freq["abnormal_turnover"]["total_days"] == 3


def test_markdown_table_has_all_horizons(dataset, dates):
    def fill(b):
        b.flat(BASE, dates[:21], price=10.0, turnover=2.0)
        b.bar(BASE, dates[21], close=10.0, pre_close=10.0, pct_chg=0.0, turnover=16.0)

    ds, _, _ = dataset(fill)
    _, table = replay(ds, dates[19], dates[22], rule_ids=["abnormal_turnover"])
    md = format_markdown(table)
    assert "abnormal_turnover" in md
    assert "| 1d |" in md and "| 3d |" in md and "| 5d |" in md
    assert "超额" in md and "t 值" in md
