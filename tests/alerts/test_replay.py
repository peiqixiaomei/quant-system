"""回放统计口径：超额 = 个股收益 − 同期全市场均值；t 值与胜率。"""
from __future__ import annotations


import pytest

from alerts.replay import (
    ForwardReturns,
    _horizon_stats,
    cluster_se,
    format_markdown,
    frequency_table,
    replay,
)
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


def test_cluster_se_hand_computed():
    """两个交易日各 3 条、簇内完全同值：簇间方差远大于簇内，聚类 SE 必须更大。

    excess = [0.05,0.05,0.05, -0.01,-0.01,-0.01]，mean=0.02
    day1 残差和 0.09，day2 残差和 -0.09，G=2
    se_cluster = sqrt(2/(2-1) * (0.09² + 0.09²)) / 6 = sqrt(0.0324)/6 = 0.03
    se_iid = sd([±0.03×3]) / sqrt(6) = 0.032863 / 2.449490 ≈ 0.013417
    """
    excess = [0.05, 0.05, 0.05, -0.01, -0.01, -0.01]
    groups = ["2025-01-02"] * 3 + ["2025-01-03"] * 3
    se_c, g = cluster_se(excess, groups)
    assert g == 2
    assert se_c == pytest.approx(0.03, rel=1e-9)

    pairs = [(x, 0.0) for x in excess]
    hs = _horizon_stats(pairs, groups)
    assert hs.excess_se_cluster == pytest.approx(0.03, rel=1e-9)
    # 样本标准差 = 0.03*sqrt(6/5)（6 个观测、样本 sd 的自由度 5）
    assert hs.excess_se == pytest.approx(0.03 * (6 / 5) ** 0.5 / 6 ** 0.5, rel=1e-12)
    assert hs.excess_se_cluster > hs.excess_se
    assert hs.t_cluster == pytest.approx(0.02 / 0.03, rel=1e-9)
    assert hs.t == pytest.approx(0.02 / hs.excess_se, rel=1e-9)
    assert abs(hs.t_cluster) < abs(hs.t)


def test_cluster_se_equals_iid_when_one_obs_per_day():
    excess = [0.03, -0.01, 0.07, 0.02]
    groups = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"]
    se_c, g = cluster_se(excess, groups)
    hs = _horizon_stats([(x, 0.0) for x in excess], groups)
    assert g == 4
    assert se_c == pytest.approx(hs.excess_se, rel=1e-9)
    assert hs.t_cluster == pytest.approx(hs.t, rel=1e-9)


def test_cluster_se_single_cluster_undefined():
    se_c, g = cluster_se([0.01, 0.02, 0.03], ["2025-01-02"] * 3)
    assert g == 1 and se_c == 0.0
    hs = _horizon_stats([(0.01, 0.0), (0.02, 0.0), (0.03, 0.0)], ["d"] * 3)
    assert hs.n_clusters == 1 and hs.excess_se_cluster == 0.0 and hs.t_cluster == 0.0


def test_cluster_se_rejects_mismatched_groups():
    with pytest.raises(ValueError, match="groups"):
        _horizon_stats([(0.01, 0.0)], ["a", "b"])


def test_to_dict_has_both_t_columns():
    hs = _horizon_stats(
        [(0.05, 0.0), (0.05, 0.0), (0.05, 0.0), (-0.01, 0.0), (-0.01, 0.0), (-0.01, 0.0)],
        ["d1"] * 3 + ["d2"] * 3,
    )
    d = hs.to_dict()
    assert d["t"] == pytest.approx(1.49, abs=0.01)  # 0.02/0.013417
    assert d["t_cluster"] == pytest.approx(0.67, abs=0.01)  # 0.02/0.03
    assert d["n_clusters"] == 2
    assert d["excess_se_cluster_pct"] == pytest.approx(3.0, abs=0.001)
    assert d["excess_se_pct"] == pytest.approx(1.342, abs=0.01)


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
