"""稳健性与重采样：参数扰动、分年、起点敏感、股票池 bootstrap、随机基准。

所有随机过程都必须显式传 ``seed`` 并在结果里回写，保证两次报告可比。
本模块只依赖 ``engine.data`` / ``engine.calendar`` / ``engine.metrics``，
不读数据库、不跑信号，便于单元测试。
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Callable, Iterable, Sequence

from engine import metrics
from engine.calendar import TradingCalendar
from engine.data import DataStore


# ---------------------------------------------------------------------------
# 参数扰动
# ---------------------------------------------------------------------------


def perturb_params(params: dict, pct: float = 0.20) -> list[dict]:
    """对每个数值参数单独做 +/- pct 扰动，返回变体列表。

    - int 参数按四舍五入取整，且至少为 1（``min_streak=1`` 无意义，但这里只做
      机械扰动，业务下限由信号自己校验）；
    - bool 是 int 的子类，必须排除；
    - str / None 不扰动。
    """
    if not 0.0 < pct < 1.0:
        raise ValueError(f"pct 必须在 (0,1): {pct}")
    variants: list[dict] = []
    for key in sorted(params):
        value = params[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        for sign in (-1, 1):
            new_value = value * (1.0 + sign * pct)
            if isinstance(value, int):
                new_value = max(1, int(round(new_value)))
            else:
                new_value = round(float(new_value), 6)
            if new_value == value:
                continue
            variant = dict(params)
            variant[key] = new_value
            variants.append(
                {
                    "param": key,
                    "delta_pct": sign * pct,
                    "base": value,
                    "value": new_value,
                    "params": variant,
                }
            )
    return variants


def parameter_robustness(
    base_params: dict,
    run: Callable[[dict], dict],
    *,
    pct: float = 0.20,
    metric: str = "annual_return",
) -> dict:
    """跑基准 + 每个单参数扰动，返回表格与「脆弱参数」列表。

    ``run(params)`` 必须返回至少含 ``metric`` 的 dict（通常是 ``metrics()``）。
    若某变体抛错，记录 ``error`` 而不是中断整张表。
    """
    base = run(base_params)
    rows = [
        {
            "param": "base",
            "delta_pct": 0.0,
            "value": None,
            "params": dict(base_params),
            "metric": base.get(metric),
            "change": 0.0,
            "error": None,
        }
    ]
    base_value = base.get(metric)
    for variant in perturb_params(base_params, pct):
        try:
            out = run(variant["params"])
            value = out.get(metric)
            change = None if value is None or base_value in (None, 0) else value - base_value
            error = None
        except Exception as exc:  # noqa: BLE001 - 报告要保留失败原因
            value, change, error = None, None, f"{type(exc).__name__}: {exc}"
        rows.append(
            {
                "param": variant["param"],
                "delta_pct": variant["delta_pct"],
                "value": variant["value"],
                "params": variant["params"],
                "metric": value,
                "change": change,
                "error": error,
            }
        )
    # 只有「从正收益被扰动到非正」才算过拟合断裂；负基准下再变得更负不是
    # 参数脆弱，而是策略本来就没有 alpha。成本敏感性与多重检验另行判断。
    fragile = [
        row["param"]
        for row in rows
        if row["param"] != "base"
        and (
            row["error"] is not None
            or row["change"] is None
            or (base_value is not None and base_value > 0
                and row["metric"] is not None and row["metric"] <= 0)
        )
    ]
    return {
        "metric": metric,
        "pct": pct,
        "base": base_value,
        "rows": rows,
        "fragile_params": sorted(set(fragile)),
        "breaks_positive": sorted(set(fragile)),
        "max_abs_change": max(
            (abs(r["change"]) for r in rows if r["change"] is not None),
            default=0.0,
        ),
    }


# ---------------------------------------------------------------------------
# 时间稳健性
# ---------------------------------------------------------------------------


def yearly_metrics(
    dates: Sequence[str], equity: Sequence[float], pnls: Sequence[float] = ()
) -> list[dict]:
    """按自然年切净值，返回每年收益/夏普/最大回撤/样本数。

    收益按年内首尾净值算；跨年首日沿用上一年末净值，避免把 12/31 -> 1/2 的
    跳空算进新年。夏普用年内日收益，样本不足 2 天返回 0。
    """
    if len(dates) != len(equity):
        raise ValueError("dates 与 equity 长度不一致")
    if not dates:
        return []
    groups: dict[str, list[tuple[str, float]]] = {}
    for d, e in zip(dates, equity):
        groups.setdefault(str(d)[:4], []).append((str(d)[:10], float(e)))
    out = []
    prev_close = None
    for year in sorted(groups):
        rows = groups[year]
        eq = [v for _, v in rows]
        start = prev_close if prev_close is not None else eq[0]
        ret = eq[-1] / start - 1.0 if start > 0 else 0.0
        out.append(
            {
                "year": year,
                "start_date": rows[0][0],
                "end_date": rows[-1][0],
                "n_days": len(rows),
                "return": ret,
                "annual_return": metrics.annualized_return([start] + eq),
                "sharpe": metrics.sharpe([start] + eq),
                "max_drawdown": metrics.max_drawdown([start] + eq),
                "trades": len(pnls) if year == str(dates[-1])[:4] else None,
            }
        )
        prev_close = eq[-1]
    return out


def time_robustness(
    dates: Sequence[str], equity: Sequence[float], pnls: Sequence[float] = ()
) -> dict:
    """分年 + 集中度：最好一年贡献了多少总收益。"""
    rows = yearly_metrics(dates, equity, pnls)
    if not rows:
        return {
            "years": [],
            "best_year": None,
            "worst_year": None,
            "positive_years": 0,
            "n_years": 0,
            "best_year_share_of_gain": None,
        }
    best = max(rows, key=lambda r: r["return"])
    worst = min(rows, key=lambda r: r["return"])
    total = equity[-1] / equity[0] - 1.0 if len(equity) > 1 and equity[0] > 0 else 0.0
    share = None
    if total > 0 and best["return"] > 0:
        share = best["return"] / total
    return {
        "years": rows,
        "best_year": best["year"],
        "worst_year": worst["year"],
        "positive_years": sum(1 for r in rows if r["return"] > 0),
        "n_years": len(rows),
        "best_year_share_of_gain": share,
        "total_return": total,
    }


# ---------------------------------------------------------------------------
# 起点敏感性
# ---------------------------------------------------------------------------


def start_dates(
    calendar: TradingCalendar, start: str, end: str, step_sessions: int = 60, max_runs: int = 6
) -> list[str]:
    """从 ``start`` 起按交易日步长生成起点，最后一个不晚于 end。"""
    dates = calendar.between(start, end)
    if not dates:
        return []
    out = []
    for i in range(0, len(dates), max(1, step_sessions)):
        if len(dates) - i >= 60 or i == 0:
            out.append(dates[i])
        if len(out) >= max_runs:
            break
    return out


def start_date_sensitivity(
    starts: Iterable[str],
    run: Callable[[str], dict],
    *,
    metric: str = "annual_return",
) -> dict:
    """对每个起点跑一次，返回分布与最好/最差。"""
    rows = []
    for start in starts:
        try:
            out = run(start)
            rows.append({"start": start, "metric": out.get(metric), "error": None, "result": out})
        except Exception as exc:  # noqa: BLE001
            rows.append(
                {
                    "start": start,
                    "metric": None,
                    "error": f"{type(exc).__name__}: {exc}",
                    "result": None,
                }
            )
    values = [r["metric"] for r in rows if r["metric"] is not None]
    return {
        "metric": metric,
        "rows": rows,
        "n": len(values),
        "min": min(values) if values else None,
        "max": max(values) if values else None,
        "mean": sum(values) / len(values) if values else None,
        "positive": sum(1 for v in values if v > 0),
    }


# ---------------------------------------------------------------------------
# 股票池 bootstrap
# ---------------------------------------------------------------------------


def random_subset(codes: Sequence[str], fraction: float, rng: random.Random) -> list[str]:
    """无放回抽取 ``round(n*fraction)`` 只股票，保持代码升序。"""
    if not 0.0 < fraction <= 1.0:
        raise ValueError(f"fraction 必须在 (0,1]: {fraction}")
    n = max(1, int(round(len(codes) * fraction)))
    picked = rng.sample(list(codes), n)
    return sorted(picked)


def universe_bootstrap(
    store: DataStore,
    dates: Sequence[str],
    *,
    fraction: float = 0.80,
    n_boot: int = 500,
    seed: int = 0,
) -> dict:
    """随机 80% 股票池的等权基准年化收益分布。

    这是**基准的抽样分布**：回答「换一批股票，等权市场收益会差多少」。
    不是策略本身的收益分布；策略的抽样分布用 ``bootstrap_trade_returns``。
    """
    codes = [c for c in store.codes() if any(store.bar(c, d) for d in dates)]
    if not codes:
        raise ValueError("区间内无可用股票")
    rng = random.Random(seed)
    annual = []
    for _ in range(n_boot):
        subset = random_subset(codes, fraction, rng)
        eq = _subset_equal_weight_equity(store, dates, subset)
        annual.append(metrics.annualized_return(eq))
    annual.sort()
    return {
        "seed": seed,
        "n_boot": n_boot,
        "fraction": fraction,
        "universe_size": len(codes),
        "subset_size": max(1, int(round(len(codes) * fraction))),
        "annual_returns": annual,
        "mean": sum(annual) / len(annual),
        "p5": _quantile(annual, 0.05),
        "p50": _quantile(annual, 0.50),
        "p95": _quantile(annual, 0.95),
        "min": annual[0],
        "max": annual[-1],
    }


def strategy_universe_bootstrap(
    codes: Sequence[str],
    run: Callable[[list[str]], dict],
    *,
    fraction: float = 0.80,
    n_boot: int = 20,
    seed: int = 0,
    metric: str = "annual_return",
) -> dict:
    """策略层面的股票池 bootstrap：随机抽 80% 股票，重跑策略。

    ``run(subset)`` 负责把子股票池注入信号/组合并返回指标。报告里用缓存过的
    信号行做过滤，避免每个 draw 重新计算信号；这会低估「信号逻辑本身依赖
    全市场排名」的影响，报告必须注明。
    """
    if not codes:
        raise ValueError("股票池为空")
    if n_boot <= 0:
        raise ValueError(f"n_boot 必须为正: {n_boot}")
    rng = random.Random(seed)
    rows = []
    for _ in range(n_boot):
        subset = random_subset(codes, fraction, rng)
        try:
            out = run(subset)
            rows.append({"n_codes": len(subset), "metric": out.get(metric), "error": None})
        except Exception as exc:  # noqa: BLE001
            rows.append(
                {
                    "n_codes": len(subset),
                    "metric": None,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
    values = sorted(r["metric"] for r in rows if r["metric"] is not None)
    return {
        "seed": seed,
        "n_boot": n_boot,
        "fraction": fraction,
        "universe_size": len(codes),
        "subset_size": max(1, int(round(len(codes) * fraction))),
        "metric": metric,
        "values": values,
        "mean": sum(values) / len(values) if values else None,
        "p5": _quantile(values, 0.05) if values else None,
        "p50": _quantile(values, 0.50) if values else None,
        "p95": _quantile(values, 0.95) if values else None,
        "positive": sum(1 for v in values if v > 0),
        "n": len(values),
        "errors": sum(1 for r in rows if r["error"]),
    }


def _subset_equal_weight_equity(
    store: DataStore, dates: Sequence[str], codes: Sequence[str]
) -> list[float]:
    """给定固定股票池，按日等权再平衡的净值（起点 1.0）。"""
    eq = [1.0]
    for prev_date, d in zip(dates, dates[1:]):
        rets = []
        for code in codes:
            a = store.bar(code, prev_date)
            b = store.bar(code, d)
            if a is None or b is None or a.close is None or b.close is None:
                continue
            if a.close > 0:
                rets.append(b.close / a.close - 1.0)
        r = sum(rets) / len(rets) if rets else 0.0
        eq.append(eq[-1] * (1.0 + r))
    return eq


def bootstrap_trade_returns(pnls: Sequence[float], *, n_boot: int = 2000, seed: int = 0) -> dict:
    """对已实现交易盈亏做 bootstrap，估计平均每笔盈亏的分布。"""
    xs = [float(p) for p in pnls]
    if not xs:
        return {
            "n": 0,
            "n_boot": n_boot,
            "seed": seed,
            "mean": 0.0,
            "ci_low": 0.0,
            "ci_high": 0.0,
            "positive_share": None,
        }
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
        "mean": sum(xs) / n,
        "ci_low": _quantile(means, 0.025),
        "ci_high": _quantile(means, 0.975),
        "p5": _quantile(means, 0.05),
        "p50": _quantile(means, 0.50),
        "p95": _quantile(means, 0.95),
        "positive_share": sum(1 for m in means if m > 0) / len(means),
    }


# ---------------------------------------------------------------------------
# 随机选股基准
# ---------------------------------------------------------------------------


def random_stock_benchmark(
    store: DataStore,
    dates: Sequence[str],
    *,
    n_stocks: int = 5,
    n_draws: int = 1000,
    seed: int = 0,
) -> dict:
    """随机等权 N 只股票、同区间、无成本的年化收益分布。

    每次抽取后固定股票池，按日等权再平衡；与 ``cohort.benchmark_equity`` 的
    等权口径一致，但只持有 N 只，用于回答「随便买 5 只能不能赢」。
    """
    if n_stocks <= 0:
        raise ValueError(f"n_stocks 必须为正: {n_stocks}")
    codes = [c for c in store.codes() if any(store.bar(c, d) for d in dates)]
    # 小样本库（单测/残缺数据）不足 N 只时，退化为全市场随机排序；报告会记录
    # ``requested_stocks`` 与 ``effective_stocks``，不能把它当成完整的 5 股基准。
    effective = min(n_stocks, len(codes))
    if effective <= 0:
        raise ValueError("区间内无可用股票")
    rng = random.Random(seed)
    annual = []
    for _ in range(n_draws):
        basket = rng.sample(codes, effective)
        eq = _subset_equal_weight_equity(store, dates, basket)
        annual.append(metrics.annualized_return(eq))
    annual.sort()
    return {
        "seed": seed,
        "n_draws": n_draws,
        "n_stocks": n_stocks,
        "effective_stocks": effective,
        "universe_size": len(codes),
        "annual_returns": annual,
        "mean": sum(annual) / len(annual),
        "p5": _quantile(annual, 0.05),
        "p50": _quantile(annual, 0.50),
        "p95": _quantile(annual, 0.95),
        "min": annual[0],
        "max": annual[-1],
    }


def percentile_rank(sorted_values: Sequence[float], value: float) -> float:
    """value 在分布中的百分位（0..1，按线性插值）。"""
    if not sorted_values:
        raise ValueError("空分布")
    below = sum(1 for v in sorted_values if v < value)
    equal = sum(1 for v in sorted_values if v == value)
    return (below + 0.5 * equal) / len(sorted_values)


def _quantile(sorted_values: Sequence[float], q: float) -> float:
    if not sorted_values:
        return 0.0
    pos = q * (len(sorted_values) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return float(sorted_values[lo])
    frac = pos - lo
    return float(sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac)


@dataclass
class RobustnessConfig:
    param_pct: float = 0.20
    universe_fraction: float = 0.80
    n_boot: int = 500
    n_random_draws: int = 1000
    n_random_stocks: int = 5
    seed: int = 20261205


__all__ = [
    "RobustnessConfig",
    "perturb_params",
    "parameter_robustness",
    "yearly_metrics",
    "time_robustness",
    "start_dates",
    "start_date_sensitivity",
    "random_subset",
    "universe_bootstrap",
    "strategy_universe_bootstrap",
    "bootstrap_trade_returns",
    "random_stock_benchmark",
    "percentile_rank",
]
