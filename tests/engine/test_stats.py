"""统计方法：已知分布 p 值、手算 BH/Bonferroni、HAC、固定 seed bootstrap。"""

from __future__ import annotations

import math

import pytest

from engine import stats


def test_normal_p_known_values():
    assert stats.normal_two_sided_p(0.0) == pytest.approx(1.0, abs=1e-12)
    assert stats.normal_two_sided_p(1.959963984540054) == pytest.approx(0.05, abs=1e-9)
    assert stats.normal_two_sided_p(2.5758293035489004) == pytest.approx(0.01, abs=1e-9)
    # 双侧对称
    assert stats.normal_two_sided_p(-1.96) == pytest.approx(
        stats.normal_two_sided_p(1.96), abs=1e-15
    )


def test_t_p_known_values():
    # 查表：df=10, t=2.228 -> 双侧 0.05；t=2.0 -> 0.0734
    assert stats.t_two_sided_p(2.228, 10) == pytest.approx(0.05, abs=5e-4)
    assert stats.t_two_sided_p(2.0, 10) == pytest.approx(0.0734, abs=5e-4)
    assert stats.t_two_sided_p(0.0, 10) == pytest.approx(1.0)
    assert stats.t_two_sided_p(2.228, 10) == pytest.approx(
        stats.t_two_sided_p(-2.228, 10), abs=1e-12
    )


def test_t_ppf_inverts_cdf():
    for df in (1, 5, 10, 30):
        for q in (0.9, 0.975, 0.99):
            t = stats.t_ppf(q, df)
            assert stats.t_cdf(t, df) == pytest.approx(q, abs=1e-8)


def test_t_invalid_df():
    with pytest.raises(ValueError):
        stats.t_two_sided_p(1.0, 0)


def test_bonferroni_hand_computed():
    out = stats.bonferroni([0.01, 0.04, 0.03], alpha=0.05)
    assert out["tested_n"] == 3
    assert out["n_p_values"] == 3
    assert out["expected_false_positives"] == pytest.approx(0.15)
    assert out["adjusted_p_values"] == pytest.approx([0.03, 0.12, 0.09])
    assert out["reject"] == [True, False, False]
    assert out["n_rejected"] == 1


def test_bonferroni_m_larger_than_p_values():
    """m 可以大于 p 值个数：无 p 值的尝试也计入校正（最坏情况上界）。"""
    out = stats.bonferroni([0.01, 0.04, 0.03], alpha=0.05, m=10)
    assert out["tested_n"] == 10
    assert out["n_p_values"] == 3
    assert out["expected_false_positives"] == pytest.approx(0.5)
    assert out["adjusted_p_values"] == pytest.approx([0.1, 0.4, 0.3])
    assert out["reject"] == [False, False, False]
    assert out["n_rejected"] == 0
    # 手算：0.01 * 10 = 0.1；0.004 * 30 截到 1。
    assert stats.bonferroni([0.004], m=30)["adjusted_p_values"] == pytest.approx([0.12])
    assert stats.bonferroni([0.5], m=30)["adjusted_p_values"] == [1.0]


def test_bonferroni_m_none_defaults_to_p_value_count():
    out = stats.bonferroni([0.01, 0.02])
    assert out["tested_n"] == 2
    assert out["n_p_values"] == 2


def test_bonferroni_rejects_m_smaller_than_p_values():
    with pytest.raises(ValueError):
        stats.bonferroni([0.01, 0.02, 0.03], m=2)


def test_benjamini_hochberg_hand_computed():
    # p = [0.01, 0.04, 0.03, 0.005], m=4
    # 升序 [0.005(rank1), 0.01(rank2), 0.03(rank3), 0.04(rank4)]
    # raw adj: [0.02, 0.02, 0.04, 0.04] -> step-up monotone [0.02,0.02,0.04,0.04]
    # 映射回原序：[0.02, 0.04, 0.04, 0.02]
    out = stats.benjamini_hochberg([0.01, 0.04, 0.03, 0.005], alpha=0.05)
    assert out["tested_n"] == 4
    assert out["adjusted_p_values"] == pytest.approx([0.02, 0.04, 0.04, 0.02])
    assert out["reject"] == [True, True, True, True]
    assert out["n_rejected"] == 4


def test_bh_is_monotone_in_p():
    ps = [0.9, 0.01, 0.5, 0.2, 0.04]
    out = stats.benjamini_hochberg(ps)
    pairs = sorted(zip(ps, out["adjusted_p_values"]))
    for (_, a), (_, b) in zip(pairs, pairs[1:]):
        assert a <= b + 1e-12


def test_multiple_testing_reports_expected_false_positives():
    out = stats.multiple_testing([0.01, 0.02, 0.5], alpha=0.05)
    assert out["tested_n"] == 3
    assert out["expected_false_positives"] == pytest.approx(0.15)
    assert out["bonferroni"]["method"] == "bonferroni"
    assert out["benjamini_hochberg"]["method"] == "benjamini_hochberg"


def test_multiple_testing_rejects_bad_input():
    with pytest.raises(ValueError):
        stats.bonferroni([1.1])
    with pytest.raises(ValueError):
        stats.bonferroni([0.1], alpha=0.0)
    with pytest.raises(ValueError):
        stats.benjamini_hochberg([-0.1])


def test_newey_west_hand_computed_iid():
    # 样本 [1,-1,1,-1] 均值 0；OLS var = 4/3 / 4 = 1/3 -> se = 0.57735
    out = stats.newey_west_se([1.0, -1.0, 1.0, -1.0], lags=1)
    assert out["mean"] == pytest.approx(0.0)
    assert stats.ols_se([1.0, -1.0, 1.0, -1.0]) == pytest.approx(math.sqrt(1 / 3))
    # lag1 自协方差为负（-1），HAC 方差小于 iid 方差
    assert out["se"] < stats.ols_se([1.0, -1.0, 1.0, -1.0])


def test_newey_west_positive_autocorrelation_reduces_t():
    # AR(1) 正相关序列：HAC se 应大于 iid se，t 更小
    import random

    rng = random.Random(3)
    xs = []
    x = 0.01
    for i in range(200):
        x = 0.9 * x + rng.gauss(0.0, 0.02)
        xs.append(x)
    hac = stats.newey_west_se(xs, lags=5)
    assert hac["se"] > stats.ols_se(xs)
    assert abs(stats.mean_significance(xs, lags=5)["t"]) < abs(
        stats.mean_significance(xs, lags=0)["t"]
    )


def test_mean_significance_known_sample():
    # 10 个观测，均值 1，样本标准差 sqrt(10/9)；
    # HAC(lags=0) se = sqrt(sample_var/10) = 1/3 -> t = 3
    xs = [0.0, 2.0] * 5
    out = stats.mean_significance(xs, lags=0)
    assert out["mean"] == pytest.approx(1.0)
    assert out["se"] == pytest.approx(math.sqrt(1.0 / 9.0))
    assert out["t"] == pytest.approx(3.0)
    assert out["df"] == 9
    assert out["p_value"] == pytest.approx(stats.t_two_sided_p(3.0, 9))


def test_mean_significance_constant_series():
    out = stats.mean_significance([0.01] * 20)
    assert out["se"] == 0.0
    assert out["p_value"] == 1.0
    assert out["significant"] is False


def test_percentile_linear_interpolation():
    xs = [0.0, 10.0, 20.0, 30.0]
    assert stats.percentile(xs, 0.0) == 0.0
    assert stats.percentile(xs, 0.5) == pytest.approx(15.0)
    assert stats.percentile(xs, 1.0) == 30.0
    assert stats.percentile(xs, 0.25) == pytest.approx(7.5)


def test_bootstrap_seeded_and_reproducible():
    xs = [0.01, -0.02, 0.03, 0.0, 0.015, -0.005, 0.02, 0.01]
    a = stats.bootstrap_mean(xs, n_boot=500, seed=7)
    b = stats.bootstrap_mean(xs, n_boot=500, seed=7)
    c = stats.bootstrap_mean(xs, n_boot=500, seed=8)
    assert a == b
    assert a["seed"] == 7
    assert a["ci_low"] <= a["p50"] <= a["ci_high"]
    assert a["p50"] != c["p50"] or a["ci_low"] != c["ci_low"]


def test_bootstrap_stat_known_statistic():
    xs = [1.0, 2.0, 3.0, 4.0]
    out = stats.bootstrap_stat(xs, lambda s: sum(s) / len(s), n_boot=200, seed=1)
    assert out["point"] == pytest.approx(2.5)
    assert out["ci_low"] <= out["point"] <= out["ci_high"]


def test_mean_returns_matches_manual():
    assert stats.mean_returns([100.0, 110.0, 99.0]) == pytest.approx([0.1, -0.1])
