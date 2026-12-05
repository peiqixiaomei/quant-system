"""Cross-sectional factor evaluation: RankIC, quintiles, decay, turnover.

All functions are pure with respect to the inputs and operate on the global
trading calendar.  A factor value at ``t`` is paired with the label
``adj_open[t+1+h] / adj_open[t+1] - 1``; weekly rebalancing samples every
``rebalance``-th calendar session, so with ``rebalance == h == 5`` labels do
not overlap.

Spearman correlation is computed as Pearson correlation of average ranks, so
ties are handled exactly like ``scipy.stats.spearmanr`` without a SciPy
dependency.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

import numpy as np
import pandas as pd

from research.data import MarketData
from research.factors import Factor


@dataclass(frozen=True)
class EvalConfig:
    horizon: int = 5
    rebalance: int = 5
    n_groups: int = 5
    train_frac: float = 0.65
    winsor: tuple[float, float] = (0.01, 0.99)
    min_names: int = 20
    periods_per_year: int = 52
    decay_lags: tuple[int, ...] = (1, 5, 10, 20)

    def as_dict(self) -> dict[str, object]:
        return {
            "horizon": self.horizon,
            "rebalance": self.rebalance,
            "n_groups": self.n_groups,
            "train_frac": self.train_frac,
            "winsor": list(self.winsor),
            "min_names": self.min_names,
            "periods_per_year": self.periods_per_year,
            "decay_lags": list(self.decay_lags),
        }


@dataclass(frozen=True)
class Split:
    train_dates: pd.DatetimeIndex
    test_dates: pd.DatetimeIndex

    @property
    def cut(self) -> pd.Timestamp:
        return self.test_dates[0]

    def as_dict(self) -> dict[str, object]:
        return {
            "train_start": self.train_dates[0].strftime("%Y-%m-%d"),
            "train_end": self.train_dates[-1].strftime("%Y-%m-%d"),
            "test_start": self.test_dates[0].strftime("%Y-%m-%d"),
            "test_end": self.test_dates[-1].strftime("%Y-%m-%d"),
            "train_days": int(len(self.train_dates)),
            "test_days": int(len(self.test_dates)),
            "cut": self.cut.strftime("%Y-%m-%d"),
        }


def time_split(dates: pd.DatetimeIndex, train_frac: float = 0.65) -> Split:
    """Chronological split with no overlap: train max < test min."""
    if not 0 < train_frac < 1:
        raise ValueError("train_frac must be in (0, 1)")
    ordered = pd.DatetimeIndex(sorted(pd.DatetimeIndex(dates).unique()))
    if len(ordered) < 2:
        raise ValueError("need at least two dates to split")
    cut = max(1, min(len(ordered) - 1, int(np.floor(len(ordered) * train_frac))))
    train, test = ordered[:cut], ordered[cut:]
    if train.max() >= test.min():
        raise AssertionError("train/test split overlaps")
    return Split(train_dates=train, test_dates=test)


def _spearman(x: np.ndarray, y: np.ndarray) -> float:
    if len(x) < 2:
        return float("nan")
    rx = pd.Series(x).rank(method="average").to_numpy(dtype=float)
    ry = pd.Series(y).rank(method="average").to_numpy(dtype=float)
    if rx.std(ddof=0) == 0 or ry.std(ddof=0) == 0:
        return float("nan")
    return float(np.corrcoef(rx, ry)[0, 1])


def winsorize_cross_section(
    values: pd.Series, limits: tuple[float, float] = (0.01, 0.99)
) -> pd.Series:
    """Clip one cross-section at its own quantiles; NaNs are preserved.

    A degenerate distribution (``lo >= hi``, e.g. a sparse event factor that is
    zero for at least 99% of names) is returned untouched.  Clipping such a
    section to ``[0, 0]`` would erase every real event.
    """
    valid = values.dropna()
    if valid.empty:
        return values
    if valid.nunique() <= 3:
        # Discrete event factors (-1/0/+1) have no continuous tail to clip;
        # quantile clipping would distort real events.
        return values
    lo, hi = valid.quantile([limits[0], limits[1]])
    if not np.isfinite(lo) or not np.isfinite(hi) or lo >= hi:
        return values
    return values.clip(lower=lo, upper=hi)


def oriented_panel(
    factor: Factor, market: MarketData, config: EvalConfig
) -> pd.DataFrame:
    """Direction-adjusted, cross-sectionally winsorized factor panel.

    ``direction=+1`` means larger raw values are expected to do better;
    ``direction=-1`` flips the score so every evaluated score is
    "higher is better".
    """
    raw = factor.compute(market)
    score = raw * factor.meta.direction
    include_st = factor.meta.universe == "st_inclusive"
    eligible = market.eligible_universe(include_st=include_st)
    out = pd.DataFrame(np.nan, index=score.index, columns=score.columns)
    for ts in score.index:
        mask = score.loc[ts].notna() & eligible.loc[ts]
        if not mask.any():
            continue
        section = winsorize_cross_section(score.loc[ts].where(mask), config.winsor)
        out.loc[ts] = section
    return out


def ic_series(
    scores: pd.DataFrame,
    fwd: pd.DataFrame,
    dates: Sequence[pd.Timestamp],
    *,
    min_names: int = 20,
) -> pd.Series:
    """Spearman IC per date using only rows valid in both inputs."""
    out: dict[pd.Timestamp, float] = {}
    for ts in dates:
        if ts not in scores.index or ts not in fwd.index:
            continue
        joined = pd.concat(
            [scores.loc[ts].rename("score"), fwd.loc[ts].rename("fwd")], axis=1
        ).dropna()
        if len(joined) < min_names:
            continue
        out[ts] = _spearman(joined["score"].to_numpy(), joined["fwd"].to_numpy())
    return pd.Series(out, dtype="float64").sort_index()


def ic_metrics(series: pd.Series) -> dict[str, float | int]:
    clean = series.dropna()
    n = int(len(clean))
    if n == 0:
        return {
            "n_sections": 0,
            "ic_mean": float("nan"),
            "ic_std": float("nan"),
            "icir": float("nan"),
            "t_stat": float("nan"),
            "pos_ratio": float("nan"),
        }
    mean = float(clean.mean())
    std = float(clean.std(ddof=1)) if n > 1 else float("nan")
    icir = mean / std if std and np.isfinite(std) and std > 0 else float("nan")
    t_stat = icir * np.sqrt(n) if np.isfinite(icir) else float("nan")
    return {
        "n_sections": n,
        "ic_mean": mean,
        "ic_std": std,
        "icir": icir,
        "t_stat": float(t_stat),
        "pos_ratio": float((clean > 0).mean()),
    }


def group_returns(
    scores: pd.DataFrame,
    fwd: pd.DataFrame,
    dates: Sequence[pd.Timestamp],
    *,
    n_groups: int = 5,
    min_names: int = 20,
) -> pd.DataFrame:
    """Equal-weight forward return per group, indexed by date, columns 1..N.

    Ties are broken by first occurrence so groups are always equal-sized.
    Dates with fewer than ``n_groups`` distinct factor values are skipped
    because the grouping would be arbitrary.
    """
    rows: dict[pd.Timestamp, list[float]] = {}
    for ts in dates:
        if ts not in scores.index or ts not in fwd.index:
            continue
        joined = pd.concat(
            [scores.loc[ts].rename("score"), fwd.loc[ts].rename("fwd")], axis=1
        ).dropna()
        if len(joined) < min_names or joined["score"].nunique() < n_groups:
            continue
        rank = joined["score"].rank(method="first")
        groups = pd.qcut(rank, n_groups, labels=False)
        means = joined.groupby(groups)["fwd"].mean()
        if len(means) < n_groups:
            continue
        rows[ts] = [float(means.loc[i]) for i in range(n_groups)]
    columns = [f"G{i + 1}" for i in range(n_groups)]
    return pd.DataFrame.from_dict(rows, orient="index", columns=columns).sort_index()


def _max_drawdown(returns: pd.Series) -> float:
    if returns.empty:
        return float("nan")
    equity = (1.0 + returns.fillna(0.0)).cumprod()
    peak = equity.cummax()
    return float((equity / peak - 1.0).min())


def long_short_metrics(
    groups: pd.DataFrame, periods_per_year: int = 52
) -> dict[str, float | int]:
    if groups.empty:
        return {
            "n_periods": 0,
            "ann_return": float("nan"),
            "sharpe": float("nan"),
            "max_drawdown": float("nan"),
            "win_rate": float("nan"),
            "period_mean": float("nan"),
        }
    ls = groups.iloc[:, -1] - groups.iloc[:, 0]
    mean = float(ls.mean())
    std = float(ls.std(ddof=1)) if len(ls) > 1 else float("nan")
    sharpe = mean / std * np.sqrt(periods_per_year) if std and std > 0 else float("nan")
    return {
        "n_periods": int(len(ls)),
        "ann_return": float(mean * periods_per_year),
        "sharpe": float(sharpe),
        "max_drawdown": _max_drawdown(ls),
        "win_rate": float((ls > 0).mean()),
        "period_mean": mean,
    }


def monotonicity(groups: pd.DataFrame) -> float:
    """Spearman between group order (1..N) and average group return."""
    if groups.empty:
        return float("nan")
    means = groups.mean(axis=0).to_numpy(dtype=float)
    order = np.arange(1, len(means) + 1, dtype=float)
    return _spearman(order, means)


def group_table(groups: pd.DataFrame, periods_per_year: int = 52) -> dict[str, object]:
    if groups.empty:
        return {"groups": {}, "monotonicity": float("nan"), "n_periods": 0}
    table: dict[str, object] = {}
    for col in groups.columns:
        series = groups[col]
        table[col] = {
            "mean": float(series.mean()),
            "ann_return": float(series.mean() * periods_per_year),
            "n_periods": int(series.notna().sum()),
        }
    return {
        "groups": table,
        "monotonicity": monotonicity(groups),
        "n_periods": int(len(groups)),
    }


def _leg_turnover(
    scores: pd.DataFrame,
    dates: Sequence[pd.Timestamp],
    *,
    leg: str = "top",
    n_groups: int = 5,
    min_names: int = 20,
) -> tuple[list[float], list[float]]:
    """Per-period membership change and rank autocorrelation for one leg.

    ``leg="top"`` is the top ``1/n_groups`` of the cross-section
    (``rank > ceil(n * (G-1) / G)``); ``leg="bottom"`` mirrors it with
    ``rank <= n - cutoff``.  Both legs share the same validity screen, so the
    returned turnover series are aligned period by period.
    """
    if leg not in {"top", "bottom"}:
        raise ValueError(f"unknown leg: {leg!r}")
    prev_members: set[str] | None = None
    prev_rank: pd.Series | None = None
    turns: list[float] = []
    autocorrs: list[float] = []
    for ts in dates:
        if ts not in scores.index:
            continue
        section = scores.loc[ts].dropna()
        if len(section) < min_names or section.nunique() < n_groups:
            continue
        rank = section.rank(method="first")
        cutoff = np.ceil(len(section) * (n_groups - 1) / n_groups)
        if leg == "top":
            members = set(section.index[rank > cutoff])
        else:
            members = set(section.index[rank <= len(section) - cutoff])
        if prev_members is not None and prev_members:
            turns.append(1.0 - len(members & prev_members) / len(prev_members))
        if prev_rank is not None:
            common = prev_rank.index.intersection(section.index)
            if len(common) >= 2:
                autocorrs.append(
                    _spearman(prev_rank.loc[common].to_numpy(), section.loc[common].to_numpy())
                )
        prev_members = members
        prev_rank = section
    return turns, autocorrs


def top_turnover(
    scores: pd.DataFrame,
    dates: Sequence[pd.Timestamp],
    *,
    n_groups: int = 5,
    min_names: int = 20,
) -> dict[str, float | int]:
    """Top-quintile membership change and cross-sectional rank autocorrelation."""
    turns, autocorrs = _leg_turnover(
        scores, dates, leg="top", n_groups=n_groups, min_names=min_names
    )
    return {
        "top_turnover_mean": float(np.mean(turns)) if turns else float("nan"),
        "rank_autocorr_mean": float(np.nanmean(autocorrs)) if autocorrs else float("nan"),
        "n_transitions": len(turns),
    }


def cost_sensitivity(
    groups: pd.DataFrame,
    scores: pd.DataFrame,
    dates: Sequence[pd.Timestamp],
    *,
    bps_per_side: Sequence[float] = (5, 10, 20, 30),
    n_groups: int = 5,
    min_names: int = 20,
    periods_per_year: int = 52,
) -> dict[str, object]:
    """Net long-short return under proportional one-way trading costs.

    Per period the long-short book trades both legs: cost is
    ``2 * (bps/1e4) * (top_turnover + bottom_turnover)``, where each turnover
    is the share of the leg's names that changed versus the previous
    rebalance.  Annualised cost is the mean per-period cost times
    ``periods_per_year``; net annual return is gross long-short annual return
    minus that cost.
    """
    top_turns, _ = _leg_turnover(
        scores, dates, leg="top", n_groups=n_groups, min_names=min_names
    )
    bottom_turns, _ = _leg_turnover(
        scores, dates, leg="bottom", n_groups=n_groups, min_names=min_names
    )
    n_periods = min(len(top_turns), len(bottom_turns))
    gross = float(long_short_metrics(groups, periods_per_year)["ann_return"])
    rows: list[dict[str, float]] = []
    if n_periods == 0:
        per_period = np.array([], dtype=float)
        mean_cost_unit = float("nan")
    else:
        per_period = np.asarray(top_turns[:n_periods]) + np.asarray(
            bottom_turns[:n_periods]
        )
        mean_cost_unit = float(per_period.mean())
    for bps in bps_per_side:
        ann_cost = float(2.0 * (bps / 1e4) * mean_cost_unit * periods_per_year)
        net = gross - ann_cost if np.isfinite(gross) else float("nan")
        rows.append({"bps": float(bps), "ann_cost": ann_cost, "net_ann_return": float(net)})
    return {
        "top_turnover": float(np.mean(top_turns)) if top_turns else float("nan"),
        "bottom_turnover": float(np.mean(bottom_turns)) if bottom_turns else float("nan"),
        "gross_ann_return": gross,
        "rows": rows,
        "n_periods": n_periods,
    }


def coverage(
    scores: pd.DataFrame,
    eligible: pd.DataFrame,
    dates: Sequence[pd.Timestamp],
) -> dict[str, float | int]:
    ratios: list[float] = []
    counts: list[int] = []
    for ts in dates:
        if ts not in scores.index or ts not in eligible.index:
            continue
        pool = eligible.loc[ts].fillna(False)
        pool_n = int(pool.sum())
        if pool_n == 0:
            continue
        valid = int((scores.loc[ts].notna() & pool).sum())
        ratios.append(valid / pool_n)
        counts.append(valid)
    if not ratios:
        return {"mean": float("nan"), "min": float("nan"), "max": float("nan"), "n_dates": 0}
    return {
        "mean": float(np.mean(ratios)),
        "min": float(np.min(ratios)),
        "max": float(np.max(ratios)),
        "n_dates": len(ratios),
        "mean_names": float(np.mean(counts)),
    }


def decay_table(
    scores: pd.DataFrame,
    fwd: pd.DataFrame,
    dates: Sequence[pd.Timestamp],
    lags: Iterable[int],
    *,
    min_names: int = 20,
) -> dict[str, dict[str, float | int]]:
    out: dict[str, dict[str, float | int]] = {}
    for lag in lags:
        lagged = scores.shift(lag) if lag else scores
        out[str(lag)] = ic_metrics(ic_series(lagged, fwd, dates, min_names=min_names))
    return out


def purge_overlapping(
    dates: Sequence[pd.Timestamp],
    calendar: pd.DatetimeIndex,
    horizon: int,
    boundary: pd.Timestamp,
) -> list[pd.Timestamp]:
    """Drop dates whose label ends on or after ``boundary``.

    Used only for the train split so a training label cannot use prices from
    the test period.
    """
    index = {ts: i for i, ts in enumerate(calendar)}
    kept: list[pd.Timestamp] = []
    for ts in dates:
        pos = index.get(ts)
        if pos is None:
            continue
        end_pos = pos + 1 + horizon
        end = calendar[end_pos] if end_pos < len(calendar) else None
        if end is not None and end >= boundary:
            continue
        kept.append(ts)
    return kept


def rebalance_dates(market: MarketData, every: int = 5) -> pd.DatetimeIndex:
    if every < 1:
        raise ValueError("rebalance step must be positive")
    return market.dates[::every]


def _evaluate_window(
    scores: pd.DataFrame,
    fwd: pd.DataFrame,
    eligible: pd.DataFrame,
    dates: Sequence[pd.Timestamp],
    config: EvalConfig,
    *,
    include_cost: bool = False,
) -> dict[str, object]:
    ic = ic_series(scores, fwd, dates, min_names=config.min_names)
    groups = group_returns(
        scores,
        fwd,
        dates,
        n_groups=config.n_groups,
        min_names=config.min_names,
    )
    out: dict[str, object] = {
        "dates": [pd.Timestamp(d).strftime("%Y-%m-%d") for d in dates],
        "ic": ic_metrics(ic),
        "ic_series": {d.strftime("%Y-%m-%d"): float(v) for d, v in ic.items()},
        "groups": group_table(groups, config.periods_per_year),
        "long_short": long_short_metrics(groups, config.periods_per_year),
        "decay": decay_table(
            scores,
            fwd,
            dates,
            config.decay_lags,
            min_names=config.min_names,
        ),
        "turnover": top_turnover(
            scores, dates, n_groups=config.n_groups, min_names=config.min_names
        ),
        "coverage": coverage(scores, eligible, dates),
    }
    if include_cost:
        out["cost"] = cost_sensitivity(
            groups,
            scores,
            dates,
            n_groups=config.n_groups,
            min_names=config.min_names,
            periods_per_year=config.periods_per_year,
        )
    return out


def evaluate_factor(
    factor: Factor,
    market: MarketData,
    config: EvalConfig | None = None,
) -> dict[str, object]:
    """Evaluate one factor on train/test/all with a fixed configuration."""
    cfg = config or EvalConfig()
    scores = oriented_panel(factor, market, cfg)
    return evaluate_scores(scores, market, factor.meta.as_dict(), cfg)


def evaluate_scores(
    scores: pd.DataFrame,
    market: MarketData,
    factor_meta: dict[str, object],
    config: EvalConfig | None = None,
) -> dict[str, object]:
    """Evaluate an already oriented/winsorized score panel (e.g. neutralized)."""
    cfg = config or EvalConfig()
    fwd = market.forward_return(cfg.horizon)
    include_st = factor_meta.get("universe") == "st_inclusive"
    eligible = market.eligible_universe(include_st=include_st)
    split = time_split(market.dates, cfg.train_frac)

    schedule = rebalance_dates(market, cfg.rebalance)
    train_sched = [d for d in schedule if d <= split.train_dates[-1]]
    train_sched = purge_overlapping(train_sched, market.dates, cfg.horizon, split.cut)
    test_sched = [d for d in schedule if d >= split.test_dates[0]]

    return {
        "factor": factor_meta,
        "config": cfg.as_dict(),
        "split": split.as_dict(),
        "train": _evaluate_window(scores, fwd, eligible, train_sched, cfg),
        "test": _evaluate_window(scores, fwd, eligible, test_sched, cfg, include_cost=True),
        "all": _evaluate_window(scores, fwd, eligible, list(schedule), cfg),
    }
