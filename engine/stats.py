"""统计方法：多重检验校正、HAC 显著性、bootstrap 区间。

本模块只做纯计算，不读数据库、不依赖 pandas/numpy，便于在报告与测试中复用。

口径说明：
- 所有 p 值默认**双侧**；需要单侧时由调用方显式换算，报告里必须注明。
- 多重检验的输入是「每个候选配置一个 p 值」。若同一份数据上跑了 m 个配置，
  即使全部无效，alpha 下也期望出现 ``m * alpha`` 个假阳性。
- walkforward 的 60 日窗口彼此不重叠，但窗口内日收益仍有自相关；对均值做
  显著性检验时用 Newey-West HAC 标准误，不能把每日收益当独立样本。
"""

from __future__ import annotations

import math
import random
import statistics
from typing import Callable, Iterable, Sequence


# ---------------------------------------------------------------------------
# 分布函数
# ---------------------------------------------------------------------------


def normal_two_sided_p(z: float) -> float:
    """标准正态双侧 p 值：``2 * (1 - Phi(|z|))``。"""
    return math.erfc(abs(float(z)) / math.sqrt(2.0))


def _betacf(a: float, b: float, x: float) -> float:
    """正则化不完全 beta 的连分式（Numerical Recipes, modified Lentz）。"""
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < tiny:
        d = tiny
    d = 1.0 / d
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 3e-14:
            break
    return h


def _betai(a: float, b: float, x: float) -> float:
    """正则化不完全 beta 函数 ``I_x(a,b)``。"""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    log_bt = (
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x)
    )
    bt = math.exp(log_bt)
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def t_two_sided_p(t: float, df: float) -> float:
    """Student t 双侧 p 值。``df`` 必须为正。"""
    df = float(df)
    if df <= 0:
        raise ValueError(f"df 必须为正: {df}")
    t = abs(float(t))
    if t == 0.0:
        return 1.0
    if math.isinf(t):
        return 0.0
    x = df / (df + t * t)
    return _betai(df / 2.0, 0.5, x)


def t_cdf(t: float, df: float) -> float:
    """Student t 累积分布。"""
    p2 = t_two_sided_p(t, df)
    return 1.0 - p2 / 2.0 if t >= 0 else p2 / 2.0


def t_ppf(q: float, df: float) -> float:
    """Student t 分位数（二分法，精度 1e-10）。"""
    if not 0.0 < q < 1.0:
        raise ValueError(f"q 必须在 (0,1): {q}")
    if q == 0.5:
        return 0.0
    if q < 0.5:
        return -t_ppf(1.0 - q, df)
    lo, hi = 0.0, 1.0
    while t_cdf(hi, df) < q:
        hi *= 2.0
        if hi > 1e6:
            raise RuntimeError("t_ppf 未收敛")
    for _ in range(100):
        mid = (lo + hi) / 2.0
        if t_cdf(mid, df) < q:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-12:
            break
    return (lo + hi) / 2.0


# ---------------------------------------------------------------------------
# 多重检验
# ---------------------------------------------------------------------------


def _validate_pvalues(p_values: Iterable[float]) -> list[float]:
    out = [float(p) for p in p_values]
    for p in out:
        if not 0.0 <= p <= 1.0:
            raise ValueError(f"p 值必须在 [0,1]: {p}")
    return out


def _validate_alpha(alpha: float) -> float:
    alpha = float(alpha)
    if not 0.0 < alpha < 1.0:
        raise ValueError(f"alpha 必须在 (0,1): {alpha}")
    return alpha


def bonferroni(p_values: Iterable[float], alpha: float = 0.05, *, m: int | None = None) -> dict:
    """Bonferroni 校正：``p_adj = min(1, p * m)``。

    ``m`` 是**尝试过的假设总数**，可以大于 ``len(p_values)``：报告里试过又放弃的
    扰动配置没有 p 值，但它们仍然消耗了「挑最好一个」的机会。Bonferroni 只依赖
    m，因此允许把这些尝试计入，得到最坏情况上界。``m=None`` 时取 ``len(ps)``；
    ``m < len(ps)`` 会低估校正强度，直接报错。
    """
    ps = _validate_pvalues(p_values)
    alpha = _validate_alpha(alpha)
    if m is None:
        m = len(ps)
    m = int(m)
    if m < len(ps):
        raise ValueError(f"m 必须 >= p 值个数: m={m}, len(p_values)={len(ps)}")
    adjusted = [min(1.0, p * m) for p in ps]
    return {
        "method": "bonferroni",
        "tested_n": m,
        "n_p_values": len(ps),
        "alpha": alpha,
        "expected_false_positives": round(m * alpha, 6),
        "p_values": ps,
        "adjusted_p_values": adjusted,
        "reject": [p <= alpha for p in adjusted],
        "n_rejected": sum(1 for p in adjusted if p <= alpha),
    }


def benjamini_hochberg(p_values: Iterable[float], alpha: float = 0.05) -> dict:
    """Benjamini-Hochberg step-up FDR 校正。

    排序后从大到小取 ``p_adj_i = min(1, min_{j>=i} p_j * m / j)``，保证 adjusted
    p 随原始 p 单调不减；最后按原始顺序返回。
    """
    ps = _validate_pvalues(p_values)
    alpha = _validate_alpha(alpha)
    m = len(ps)
    if m == 0:
        return {
            "method": "benjamini_hochberg",
            "tested_n": 0,
            "alpha": alpha,
            "expected_false_positives": 0.0,
            "p_values": [],
            "adjusted_p_values": [],
            "reject": [],
            "n_rejected": 0,
        }
    order = sorted(range(m), key=lambda i: ps[i])
    adjusted = [0.0] * m
    running = 1.0
    for rank in range(m, 0, -1):
        idx = order[rank - 1]
        running = min(running, ps[idx] * m / rank)
        adjusted[idx] = min(1.0, running)
    return {
        "method": "benjamini_hochberg",
        "tested_n": m,
        "alpha": alpha,
        "expected_false_positives": round(m * alpha, 6),
        "p_values": ps,
        "adjusted_p_values": adjusted,
        "reject": [p <= alpha for p in adjusted],
        "n_rejected": sum(1 for p in adjusted if p <= alpha),
    }


def multiple_testing(p_values: Iterable[float], alpha: float = 0.05) -> dict:
    """同时给出 Bonferroni 与 BH，并显式列出测试数与期望假阳性。"""
    ps = _validate_pvalues(p_values)
    return {
        "tested_n": len(ps),
        "alpha": float(alpha),
        "expected_false_positives": round(len(ps) * float(alpha), 6),
        "bonferroni": bonferroni(ps, alpha),
        "benjamini_hochberg": benjamini_hochberg(ps, alpha),
    }


# ---------------------------------------------------------------------------
# HAC / 均值显著性
# ---------------------------------------------------------------------------


def newey_west_se(values: Sequence[float], lags: int | None = None) -> dict:
    """样本均值的 Newey-West HAC 标准误。

    ``var(mean) = [gamma_0 + 2 * sum_l w_l gamma_l] / n``，其中
    ``gamma_l = sum_t e_t e_{t-l} / (n-1)``，``w_l = 1 - l/(L+1)``（Bartlett 核）。
    这样 ``lags=0`` 与 OLS 小样本标准误一致，便于对照。默认带宽
    ``floor(4*(n/100)^(2/9))``。
    """
    xs = [float(v) for v in values]
    n = len(xs)
    if n < 2:
        return {"n": n, "mean": xs[0] if xs else 0.0, "se": 0.0, "lags": 0, "hac_var": 0.0}
    if lags is None:
        lags = int(math.floor(4.0 * (n / 100.0) ** (2.0 / 9.0)))
    lags = max(0, min(int(lags), n - 1))
    mean = sum(xs) / n
    err = [x - mean for x in xs]
    denom = n - 1.0
    gamma0 = sum(e * e for e in err) / denom
    s = gamma0
    for lag in range(1, lags + 1):
        w = 1.0 - lag / (lags + 1.0)
        cov = sum(err[t] * err[t - lag] for t in range(lag, n)) / denom
        s += 2.0 * w * cov
    var = s / n
    # 严格常数序列的残差只剩浮点噪声（如 0.01 的二进制表示），方差应为 0。
    if all(x == xs[0] for x in xs):
        var = 0.0
    # 数值噪声可能让 HAC 方差略为负；截到 0 并保留原始值便于诊断。
    se = math.sqrt(max(0.0, var))
    return {"n": n, "mean": mean, "se": se, "lags": lags, "hac_var": var}


def ols_se(values: Sequence[float]) -> float:
    """iid 假设下样本均值的标准误（用于对照 HAC）。"""
    xs = [float(v) for v in values]
    n = len(xs)
    if n < 2:
        return 0.0
    mean = sum(xs) / n
    var = sum((x - mean) ** 2 for x in xs) / (n - 1)
    return math.sqrt(var / n)


def mean_significance(
    values: Sequence[float], *, lags: int | None = None, alpha: float = 0.05, h0: float = 0.0
) -> dict:
    """对均值做 HAC t 检验，返回 t、双侧 p、置信区间与样本量。"""
    alpha = _validate_alpha(alpha)
    xs = [float(v) for v in values]
    nw = newey_west_se(xs, lags)
    n = nw["n"]
    if n < 2 or nw["se"] <= 0:
        return {
            "n": n,
            "mean": nw["mean"],
            "se": nw["se"],
            "lags": nw["lags"],
            "t": 0.0,
            "p_value": 1.0,
            "df": max(0, n - 1),
            "ci_low": nw["mean"],
            "ci_high": nw["mean"],
            "h0": float(h0),
            "alpha": alpha,
            "significant": False,
        }
    t = (nw["mean"] - h0) / nw["se"]
    df = n - 1
    p = t_two_sided_p(t, df)
    crit = t_ppf(1.0 - alpha / 2.0, df)
    return {
        "n": n,
        "mean": nw["mean"],
        "se": nw["se"],
        "lags": nw["lags"],
        "t": t,
        "p_value": p,
        "df": df,
        "ci_low": nw["mean"] - crit * nw["se"],
        "ci_high": nw["mean"] + crit * nw["se"],
        "h0": float(h0),
        "alpha": alpha,
        "significant": p <= alpha,
    }


# ---------------------------------------------------------------------------
# Bootstrap
# ---------------------------------------------------------------------------


def percentile(sorted_values: Sequence[float], q: float) -> float:
    """线性插值分位数，``q`` in [0,1]；输入必须已排序。"""
    if not sorted_values:
        raise ValueError("空序列没有分位数")
    if not 0.0 <= q <= 1.0:
        raise ValueError(f"q 必须在 [0,1]: {q}")
    pos = q * (len(sorted_values) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_values[lo])
    frac = pos - lo
    return float(sorted_values[lo] * (1.0 - frac) + sorted_values[hi] * frac)


def bootstrap_mean(
    values: Sequence[float], *, n_boot: int = 2000, seed: int = 0, alpha: float = 0.05
) -> dict:
    """对均值做 percentile bootstrap；固定 seed 保证报告可复现。"""
    xs = [float(v) for v in values]
    if not xs:
        raise ValueError("bootstrap 需要非空样本")
    if n_boot <= 0:
        raise ValueError(f"n_boot 必须为正: {n_boot}")
    alpha = _validate_alpha(alpha)
    rng = random.Random(seed)
    n = len(xs)
    means = []
    for _ in range(n_boot):
        means.append(sum(xs[rng.randrange(n)] for _ in range(n)) / n)
    means.sort()
    return {
        "n": n,
        "n_boot": n_boot,
        "seed": seed,
        "alpha": alpha,
        "mean": sum(xs) / n,
        "ci_low": percentile(means, alpha / 2.0),
        "ci_high": percentile(means, 1.0 - alpha / 2.0),
        "p5": percentile(means, 0.05),
        "p50": percentile(means, 0.50),
        "p95": percentile(means, 0.95),
        "mean_of_means": sum(means) / len(means),
    }


def bootstrap_stat(
    values: Sequence[float],
    stat_fn: Callable[[Sequence[float]], float],
    *,
    n_boot: int = 2000,
    seed: int = 0,
    alpha: float = 0.05,
) -> dict:
    """通用 percentile bootstrap，返回统计量分布的分位数。"""
    xs = [float(v) for v in values]
    if not xs:
        raise ValueError("bootstrap 需要非空样本")
    alpha = _validate_alpha(alpha)
    rng = random.Random(seed)
    n = len(xs)
    stats = []
    for _ in range(n_boot):
        sample = [xs[rng.randrange(n)] for _ in range(n)]
        stats.append(float(stat_fn(sample)))
    stats.sort()
    return {
        "n": n,
        "n_boot": n_boot,
        "seed": seed,
        "alpha": alpha,
        "point": float(stat_fn(xs)),
        "ci_low": percentile(stats, alpha / 2.0),
        "ci_high": percentile(stats, 1.0 - alpha / 2.0),
        "p5": percentile(stats, 0.05),
        "p50": percentile(stats, 0.50),
        "p95": percentile(stats, 0.95),
        "mean": sum(stats) / len(stats),
    }


def mean_returns(equity: Sequence[float]) -> list[float]:
    """净值序列 -> 日收益（与 ``engine.metrics.daily_returns`` 同口径）。"""
    return [b / a - 1.0 if a > 0 else 0.0 for a, b in zip(equity, equity[1:])]


def median(values: Sequence[float]) -> float:
    return float(statistics.median(values)) if values else 0.0


__all__ = [
    "normal_two_sided_p",
    "t_two_sided_p",
    "t_cdf",
    "t_ppf",
    "bonferroni",
    "benjamini_hochberg",
    "multiple_testing",
    "newey_west_se",
    "ols_se",
    "mean_significance",
    "percentile",
    "bootstrap_mean",
    "bootstrap_stat",
    "mean_returns",
    "median",
]
