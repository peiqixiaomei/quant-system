"""历史回放验证：规则触发后的 1/3/5 日表现 vs 同期全市场。

**未来数据只在这里出现**：规则评估（``engine.run_range``）严格 as-of；
本模块在评估完成后才按 code/trade_date 取「未来」收盘价算收益，属于事后统计，
不回流到任何规则或预警证据。

口径：
- 收益 = 复权收盘价（close × adj_factor）从 T 日收盘到 T+n 日收盘；
- 超额 = 个股收益 − 同期全市场等权平均收益（同一批有 T+n 数据的股票）；
- 标准误两种：
  * **cluster（正确口径）**：按 ``trade_date`` 聚类，同日多条预警共享同一市场冲击，
    彼此不独立；``se = sqrt(G/(G-1) * Σ_g (Σ_{i∈g}(x_i-mean))²) / N``，
    G 为触发交易日数；
  * iid：``se = sd(x)/sqrt(N)``，忽略同日相关性、系统性低估标准误，
    **仅保留作与历史数字对照**；
- t 值 = 超额均值 / 标准误（表中 ``t`` 为 iid，``t_cluster`` 为聚类）；
- 胜率 = 绝对收益 > 0 的样本占比；
- 市场级规则（symbol=MARKET）只统计市场平均收益与胜率。
"""
from __future__ import annotations

import math
import statistics as stats
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from alerts.base import Alert
from alerts.context import Bar, Dataset
from alerts.engine import DayResult, run_range

HORIZONS = (1, 3, 5)
MARKET = "MARKET"


def _adj_close(bar: Bar) -> float | None:
    if bar.close is None:
        return None
    return bar.close * (bar.adj_factor if bar.adj_factor else 1.0)


@dataclass
class RuleStats:
    rule_id: str
    hits: int = 0
    hit_days: int = 0
    symbols: int = 0
    total_days: int = 0
    by_horizon: dict[int, dict[str, float | int]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "hits": self.hits,
            "hit_days": self.hit_days,
            "symbols": self.symbols,
            "total_days": self.total_days,
            "avg_hits_per_day": round(self.hits / self.total_days, 3) if self.total_days else 0.0,
            "by_horizon": {str(k): v for k, v in sorted(self.by_horizon.items())},
        }


class ForwardReturns:
    """事后收益表：code/date/n -> 复权收益；market(date,n) -> 等权市场收益。"""

    def __init__(self, dataset: Dataset) -> None:
        self.dataset = dataset
        self._index = {d: i for i, d in enumerate(dataset.calendar)}
        self._stock: dict[tuple[str, str, int], float] = {}
        for code in dataset.all_codes():
            seq = dataset.full_series(code)
            for i, bar in enumerate(seq):
                base = _adj_close(bar)
                if base is None or base <= 0:
                    continue
                for n in HORIZONS:
                    if i + n < len(seq):
                        fut = _adj_close(seq[i + n])
                        if fut is not None:
                            self._stock[(code, bar.trade_date, n)] = fut / base - 1.0
        self._market: dict[tuple[str, int], float | None] = {}

    def stock(self, code: str, date: str, n: int) -> float | None:
        return self._stock.get((code, date, n))

    def baseline(self, dates: Sequence[str], n: int) -> float | None:
        """全样本无条件市场均值（市场级规则的对照基准）。"""
        vals = [self.market(d, n) for d in dates]
        vals = [v for v in vals if v is not None]
        return sum(vals) / len(vals) if vals else None

    def market(self, date: str, n: int) -> float | None:
        key = (date, n)
        if key in self._market:
            return self._market[key]
        i = self._index.get(date)
        if i is None or i + n >= len(self.dataset.calendar):
            self._market[key] = None
            return None
        vals = []
        for bar in self.dataset._by_date.get(date, ()):
            v = self._stock.get((bar.code, date, n))
            if v is not None:
                vals.append(v)
        mean = sum(vals) / len(vals) if vals else None
        self._market[key] = mean
        return mean


@dataclass
class HorizonStat:
    n: int
    abs_mean: float
    market_mean: float
    excess_mean: float
    excess_se: float          # iid（仅对照）
    t: float                  # iid（仅对照）
    win_abs: float
    win_excess: float
    n_clusters: int = 0
    excess_se_cluster: float = 0.0
    t_cluster: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "n": self.n,
            "n_clusters": self.n_clusters,
            "abs_mean_pct": round(self.abs_mean * 100, 3),
            "market_mean_pct": round(self.market_mean * 100, 3),
            "excess_pct": round(self.excess_mean * 100, 3),
            # iid：仅作与历史数字对照，勿用于显著性判断。
            "excess_se_pct": round(self.excess_se * 100, 3),
            "t": round(self.t, 2),
            # cluster：按 trade_date 聚类，正确口径。
            "excess_se_cluster_pct": round(self.excess_se_cluster * 100, 3),
            "t_cluster": round(self.t_cluster, 2),
            "win_abs_pct": round(self.win_abs * 100, 1),
            "win_excess_pct": round(self.win_excess * 100, 1),
        }


def cluster_se(excess: Sequence[float], groups: Sequence[str]) -> tuple[float, int]:
    """按 ``groups``（交易日）聚类的标准误。

    同日多条预警共享同一市场冲击，彼此不独立；把每个交易日的残差和当作一个观测：

        se = sqrt( G/(G-1) * Σ_g (Σ_{i∈g}(x_i - mean))² ) / N

    ``G`` 为簇数（触发交易日数），``N`` 为样本数。``G`` 的 ``G/(G-1)`` 是
    小样本修正。G<=1 时退化为 0（无法估计）。
    """
    n = len(excess)
    if n == 0:
        return 0.0, 0
    mean = sum(excess) / n
    sums: dict[str, float] = {}
    for x, g in zip(excess, groups):
        sums[g] = sums.get(g, 0.0) + (x - mean)
    g_count = len(sums)
    if g_count <= 1:
        return 0.0, g_count
    ss = sum(s * s for s in sums.values())
    se = math.sqrt(g_count / (g_count - 1) * ss) / n
    return se, g_count


def _horizon_stats(
    pairs: Sequence[tuple[float, float]],
    groups: Sequence[str] | None = None,
) -> HorizonStat | None:
    """pairs: [(abs_return, market_return)]；groups: 每条的聚类键（交易日）。"""
    if not pairs:
        return None
    abs_r = [a for a, _ in pairs]
    ex = [a - m for a, m in pairs]
    n = len(ex)
    mean_ex = sum(ex) / n
    sd = stats.stdev(ex) if n > 1 else 0.0
    se = sd / math.sqrt(n) if n > 1 else 0.0
    t = mean_ex / se if se > 0 else 0.0
    if groups is not None:
        if len(groups) != n:
            raise ValueError("groups 长度必须与 pairs 一致")
        se_c, g_count = cluster_se(ex, groups)
    else:
        se_c, g_count = 0.0, 0
    return HorizonStat(
        n=n,
        abs_mean=sum(abs_r) / n,
        market_mean=sum(m for _, m in pairs) / n,
        excess_mean=mean_ex,
        excess_se=se,
        t=t,
        win_abs=sum(1 for a in abs_r if a > 0) / n,
        win_excess=sum(1 for e in ex if e > 0) / n,
        n_clusters=g_count,
        excess_se_cluster=se_c,
        t_cluster=mean_ex / se_c if se_c > 0 else 0.0,
    )


def replay(
    dataset: Dataset,
    start: str,
    end: str,
    rule_ids: Iterable[str] | None = None,
    overrides: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[DayResult], list[dict[str, Any]]]:
    """回放 [start, end]，返回逐日结果与逐规则统计。"""
    days = run_range(dataset, start, end, rule_ids=rule_ids, overrides=overrides)
    fwd = ForwardReturns(dataset)
    calendar = [d for d in dataset.calendar if start <= d <= end]

    collected: dict[str, list[Alert]] = {}
    for res in days:
        for a in res.alerts:
            collected.setdefault(a.rule_id, []).append(a)

    rule_ids_seen = sorted({a.rule_id for res in days for a in res.alerts})
    if rule_ids is not None:
        rule_ids_seen = sorted(set(rule_ids) | set(rule_ids_seen))

    table: list[dict[str, Any]] = []
    for rid in rule_ids_seen:
        alerts = collected.get(rid, [])
        rs = RuleStats(rule_id=rid, hits=len(alerts), total_days=len(calendar))
        rs.hit_days = len({a.trade_date for a in alerts})
        rs.symbols = len({a.symbol for a in alerts})
        is_market = bool(alerts) and all(a.symbol == MARKET for a in alerts)
        for n in HORIZONS:
            pairs: list[tuple[float, float]] = []
            groups: list[str] = []
            # 市场级规则没有横截面超额，改用「全样本无条件市场均值」作对照基准。
            baseline = fwd.baseline(calendar, n) if is_market else None
            for a in alerts:
                m = fwd.market(a.trade_date, n)
                if m is None:
                    continue
                if is_market:
                    if baseline is not None:
                        pairs.append((m, baseline))
                        groups.append(a.trade_date)
                else:
                    v = fwd.stock(a.symbol, a.trade_date, n)
                    if v is not None:
                        pairs.append((v, m))
                        groups.append(a.trade_date)
            hs = _horizon_stats(pairs, groups)
            if hs is not None:
                rs.by_horizon[n] = hs.to_dict()
        item = rs.to_dict()
        item["scope"] = "market" if is_market else "symbol"
        item["_stats"] = rs
        table.append(item)
    return days, table


def format_markdown(table: Sequence[dict[str, Any]]) -> str:
    """把回放统计渲染成报告表格（每规则 3 行：1/3/5 日）。

    ``t``（iid）只作与历史数字对照；显著性看 ``t_cluster``。
    """
    lines = [
        "| 规则 id | 范围 | 触发次数 | 触发天数 | 股票数 | 持有期 | 样本数 | 聚类数 | 绝对均值 "
        "| 同期市场均值 | 超额 | SE(cluster) | t(cluster) | t(iid，仅对照) | 胜率(绝对) "
        "| 胜率(超额) |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in table:
        for n in HORIZONS:
            h = row["by_horizon"].get(str(n))
            if not h:
                continue
            lines.append(
                f"| {row['rule_id']} | {row['scope']} | {row['hits']} | {row['hit_days']} | "
                f"{row['symbols']} | {n}d | {h['n']} | {h['n_clusters']} | "
                f"{h['abs_mean_pct']:+.2f}% | {h['market_mean_pct']:+.2f}% | "
                f"{h['excess_pct']:+.2f}% | {h['excess_se_cluster_pct']:.2f}% | "
                f"{h['t_cluster']:+.2f} | {h['t']:+.2f} | {h['win_abs_pct']:.1f}% | "
                f"{h['win_excess_pct']:.1f}% |"
            )
    lines.append("")
    lines.append(
        "注：t 值为按 trade_date 聚类的标准误（同日多条预警共享市场冲击，彼此不独立）；"
        "t(iid，仅对照) 列忽略同日相关性、系统性低估标准误，只用于与历史数字对照，"
        "显著性以 t(cluster) 为准。"
    )
    return "\n".join(lines)


def frequency_table(days: Sequence[DayResult]) -> list[dict[str, Any]]:
    """每日触发频率：触发天数 / 总交易日 / 日均条数 / 每天都有触发的规则标记。"""
    total = len(days)
    per_rule: dict[str, list[int]] = {}
    for res in days:
        counts = {rid: 0 for rid in res.rule_params}
        for a in res.alerts:
            counts[a.rule_id] = counts.get(a.rule_id, 0) + 1
        for rid, c in counts.items():
            per_rule.setdefault(rid, []).append(c)
    out = []
    for rid, series in sorted(per_rule.items()):
        active_days = sum(1 for c in series if c > 0)
        out.append(
            {
                "rule_id": rid,
                "total_days": total,
                "active_days": active_days,
                "active_day_ratio": round(active_days / total, 3) if total else 0.0,
                "alerts": sum(series),
                "avg_alerts_per_active_day": (
                    round(sum(series) / active_days, 2) if active_days else 0.0
                ),
                "every_day": active_days == total,
            }
        )
    return out
