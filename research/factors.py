"""Causal factor definitions and ST event study.

Every factor is computed only from rows at or before each ``trade_date``.
Windows are counted in observed trading rows (suspension rows are absent), and
a window is valid only when every required row is present.  The factor value
at ``t`` is available at the close of ``t``; evaluation buys at the open of
``t+1``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

import numpy as np
import pandas as pd

from research.data import MarketData


@dataclass(frozen=True)
class FactorMeta:
    name: str
    version: str
    params: dict[str, object]
    lookback: int
    requires: tuple[str, ...]
    include_today: bool
    direction: int
    formula: str
    theory: str
    winsorize: tuple[float, float] = (0.01, 0.99)
    universe: str = "non_st"
    window_note: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "version": self.version,
            "params": dict(self.params),
            "lookback": self.lookback,
            "requires": list(self.requires),
            "include_today": self.include_today,
            "direction": self.direction,
            "formula": self.formula,
            "theory": self.theory,
            "winsorize": list(self.winsorize),
            "universe": self.universe,
            "window_note": self.window_note,
        }


def _full_window(panel: pd.DataFrame, rows: int) -> pd.DataFrame:
    """True where the last ``rows`` observations are all present."""
    return panel.notna().rolling(rows, min_periods=rows).sum().eq(rows)


class Factor:
    """Base class: subclasses implement ``_compute`` and set ``meta``."""

    meta: FactorMeta

    def _compute(self, market: MarketData) -> pd.DataFrame:
        raise NotImplementedError

    def compute(self, market: MarketData, codes: Iterable[str] | None = None) -> pd.DataFrame:
        """Dates x codes factor panel; never reads beyond ``market.as_of``."""
        values = self._compute(market)
        if not isinstance(values, pd.DataFrame):
            raise TypeError(f"{self.meta.name} must return a DataFrame")
        if len(values.index) and values.index.max() > market.as_of:
            raise AssertionError("factor output escaped the as_of bound")
        if codes is not None:
            wanted = [c for c in codes if c in values.columns]
            values = values.reindex(columns=wanted)
        return values.astype("float64")

    def values_at(
        self,
        market: MarketData,
        as_of: str | pd.Timestamp,
        codes: Iterable[str] | None = None,
    ) -> pd.Series:
        """Cross-section at ``as_of``; later dates raise LookaheadError."""
        view = market.at(as_of)
        panel = self.compute(view, codes=codes)
        return panel.loc[view.as_of]

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"Factor({self.meta.name} v{self.meta.version})"


class Rev5(Factor):
    meta = FactorMeta(
        name="REV_5",
        version="1.0.0",
        params={"window": 5},
        lookback=5,
        requires=("close",),
        include_today=True,
        direction=1,
        formula="-(adj_close[t] / adj_close[t-5] - 1)",
        theory=(
            "A 股散户占比高且 T+1 交易，短期过度反应与流动性补偿容易在 5 日尺度上"
            "留下反转；越跌的股票因子值越高。"
        ),
        window_note="含当日",
    )

    def _compute(self, market: MarketData) -> pd.DataFrame:
        close = market.wide("close")
        full = _full_window(close, 6)
        past = close.shift(5)
        return (-(close / past - 1.0)).where(full)


class Mom60_20(Factor):
    meta = FactorMeta(
        name="MOM_60_20",
        version="1.0.0",
        params={"long_window": 60, "skip": 20},
        lookback=60,
        requires=("close",),
        include_today=False,
        direction=1,
        formula="adj_close[t-20] / adj_close[t-60] - 1",
        theory=(
            "动量在 A 股历史上偏弱甚至反转为短期反转，这是待检验假设而非预设；"
            "跳过最近 20 日是为了避开短期反转污染。"
        ),
        window_note="不含最近 20 日（使用 t-20 与 t-60）",
    )

    def _compute(self, market: MarketData) -> pd.DataFrame:
        close = market.wide("close")
        full = _full_window(close, 61)
        return (close.shift(20) / close.shift(60) - 1.0).where(full)


class AbTurn(Factor):
    meta = FactorMeta(
        name="ABTURN",
        version="1.0.0",
        params={"window": 20},
        lookback=21,
        requires=("turnover",),
        include_today=True,
        direction=-1,
        formula="ln(turnover[t] / mean(turnover[t-20..t-1]))",
        theory=(
            "注意力与流动性冲击推高换手，随后估值回落；A 股换手率因子长期偏负向，"
            "因此原始值越大越差，评估时按 direction=-1 反向。"
        ),
        window_note="分子含当日，分母不含当日",
    )

    def _compute(self, market: MarketData) -> pd.DataFrame:
        turnover = market.wide("turnover")
        positive = turnover.where(turnover > 0)
        baseline = positive.shift(1).rolling(20, min_periods=20).mean()
        full = _full_window(positive, 21)
        return np.log(positive / baseline).where(full & baseline.gt(0))


class LowVol20(Factor):
    meta = FactorMeta(
        name="LOWVOL_20",
        version="1.0.0",
        params={"window": 20, "ddof": 1},
        lookback=20,
        requires=("close",),
        include_today=True,
        direction=1,
        formula="-std(daily_ret[t-19..t], ddof=1), daily_ret from adj_close",
        theory=(
            "彩票偏好与杠杆约束让高波动股风险调整后收益偏低；因子取负波动，"
            "值越大代表波动越低。"
        ),
        window_note="含当日",
    )

    def _compute(self, market: MarketData) -> pd.DataFrame:
        ret = market.daily_returns()
        vol = ret.rolling(20, min_periods=20).std(ddof=1)
        return (-vol).where(_full_window(ret, 20))


class StTrans(Factor):
    meta = FactorMeta(
        name="ST_TRANS",
        version="1.0.0",
        params={"window": 20},
        lookback=20,
        requires=("is_st",),
        include_today=True,
        direction=1,
        formula=(
            "sum over t-19..t of (last_known_is_st[t-1] - is_st[t]); "
            "new ST=-1, removal=+1"
        ),
        theory=(
            "戴帽带来涨跌幅限制、机构禁投与退市风险；摘帽修复流动性与关注度。"
            "方向为摘帽越多越好，但本快照事件极少，结论只能待定。"
        ),
        universe="st_inclusive",
        window_note="含当日，要求 20 个交易日 ST 状态均已知",
    )

    def _compute(self, market: MarketData) -> pd.DataFrame:
        is_st = market.wide("is_st")
        event = _st_events(is_st)
        known = is_st.notna().rolling(20, min_periods=20).sum().eq(20)
        return event.fillna(0.0).rolling(20, min_periods=20).sum().where(known)


FACTORS: dict[str, type[Factor]] = {
    "REV_5": Rev5,
    "MOM_60_20": Mom60_20,
    "ABTURN": AbTurn,
    "LOWVOL_20": LowVol20,
    "ST_TRANS": StTrans,
}


def get_factor(name: str) -> Factor:
    try:
        return FACTORS[name]()
    except KeyError as exc:
        raise KeyError(f"unknown factor {name!r}; choose from {sorted(FACTORS)}") from exc


def all_factors() -> list[Factor]:
    return [cls() for cls in FACTORS.values()]


def _st_events(is_st: pd.DataFrame) -> pd.DataFrame:
    """State changes vs the last *known* state; NULL gap days are skipped.

    ``is_st`` has isolated NULL days even for codes with otherwise complete
    history, and a state change is often adjacent to such a gap.  Comparing
    with a causal forward-fill recovers those transitions; comparing with a
    plain ``shift`` loses them.
    """
    last_known = is_st.ffill().shift(1)
    event = last_known - is_st
    return event.where(is_st.notna() & last_known.notna() & event.ne(0))


@dataclass
class STEventStudy:
    events: pd.DataFrame
    summary: dict[str, object] = field(default_factory=dict)


def st_event_study(market: MarketData, horizon: int = 20) -> STEventStudy:
    """20-day open-to-open excess return around new ST / ST removal events.

    The benchmark is the equal-weight mean forward return of the base eligible
    pool on the event date.  Event dates are the first session with the new
    state; the return starts at the next open.
    """
    is_st = market.wide("is_st")
    event = _st_events(is_st)
    fwd = market.forward_return(horizon)
    base = market.eligible_universe(include_st=True, require_known_st=True)
    market_ret = fwd.where(base).mean(axis=1)

    rows: list[dict[str, object]] = []
    for ts in event.index:
        row = event.loc[ts]
        codes = row[row.notna() & (row != 0)].index
        for code in codes:
            if not bool(base.at[ts, code]):
                continue
            raw = fwd.at[ts, code]
            bench = market_ret.at[ts]
            if pd.isna(raw) or pd.isna(bench):
                continue
            rows.append(
                {
                    "trade_date": ts,
                    "code": code,
                    "event": "new_st" if row.at[code] < 0 else "removal",
                    "fwd_ret": float(raw),
                    "market_ret": float(bench),
                    "excess": float(raw - bench),
                }
            )
    events = pd.DataFrame(rows)
    summary: dict[str, object] = {"n_events": int(len(events))}
    if len(events):
        grouped = events.groupby("event")["excess"]
        summary["by_event"] = {
            key: {
                "n": int(series.size),
                "mean_excess": float(series.mean()),
                "median_excess": float(series.median()),
                "trimmed_mean_excess": float(
                    series.clip(
                        lower=series.quantile(0.05), upper=series.quantile(0.95)
                    ).mean()
                ),
                "max_excess": float(series.max()),
                "win_rate": float((series > 0).mean()),
            }
            for key, series in grouped
        }
    else:
        summary["by_event"] = {}
    return STEventStudy(events=events, summary=summary)
