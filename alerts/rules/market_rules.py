"""市场级（情绪）规则：产出 symbol=MARKET 的预警，用于仓位与风控，不针对个股。"""
from __future__ import annotations

from typing import Any

from alerts.base import AlertDraft, Rule, RuleSpec
from alerts.indicators import mean

MARKET = "MARKET"


def _surge(ctx: Any, trade_date: str, counter, window: int, mult: float, floor: int):
    prior = ctx.trading_days_before(trade_date, window)
    if len(prior) < window:
        return None
    base = mean([counter(d) for d in prior])
    if base is None or base <= 0:
        return None
    today = counter(trade_date)
    if today < floor or today < mult * base:
        return None
    return today, base


class LimitDownSurge(Rule):
    """跌停家数骤增：情绪转冷的量能级信号（波动放大，方向性弱）。"""

    spec = RuleSpec(
        id="limit_down_surge",
        name="跌停家数骤增",
        version="1.0.0",
        severity="high",
        scope="market",
        status="watch",
        condition=(
            "当日封死跌停家数 ≥ mult 倍的前 window 日均值，且 ≥ min_count 家。"
            "跌停按价格规则复算（前收 × (1-幅度)），不依赖 is_limit_down 标记。"
        ),
        why=(
            "跌停家数骤增是恐慌扩散的直接度量，用于当日收盘后降低次日仓位与"
            "收紧止损。回放显示它**对指数方向没有稳定预测力**（1/3/5 日超额"
            "+0.05%/+0.21%/+0.26%，按日聚类 t = 0.22/0.50/0.48，不显著），"
            "但触发后次日平均振幅从 2.14% 抬到 2.58%，"
            "因此定位为波动/风险提示而非方向信号（status=watch）。"
        ),
        inputs=(
            {"dataset": "stock_daily", "fields": ["pre_close", "low", "close", "is_st"]},
        ),
        params={
            "window": {"type": "int", "default": 20, "min": 5, "max": 120},
            "mult": {"type": "float", "default": 2.0, "min": 1.0, "max": 20.0},
            "min_count": {"type": "int", "default": 10, "min": 1, "max": 2000},
        },
        as_of_rule="只统计 trade_date 当日及之前 window 个交易日的跌停家数。",
        evidence_fields=("limit_down_count", "baseline_count", "mult", "window"),
    )

    def scan(self, ctx: Any, trade_date: str, params: dict[str, Any]) -> list[AlertDraft]:
        window = params["window"]
        mult = params["mult"]
        floor = params["min_count"]
        counter = lambda d: ctx.market_limit_counts(d)[1]  # noqa: E731
        hit = _surge(ctx, trade_date, counter, window, mult, floor)
        if hit is None:
            return []
        today, base = hit
        return [
            AlertDraft(
                symbol=MARKET,
                evidence_key=f"down_surge_x{int(mult)}",
                reason=(
                    f"跌停 {today} 家，为前 {window} 日均值 {base:.1f} 家的 "
                    f"{today / base:.1f} 倍（阈值 {floor} 家）"
                ),
                evidence={
                    "limit_down_count": today,
                    "baseline_count": round(base, 2),
                    "mult": round(today / base, 2),
                    "window": window,
                    "market_mean_pct": ctx.market_mean_pct(trade_date),
                },
            )
        ]


class LimitUpSurge(Rule):
    """涨停家数骤增：情绪转暖的量能级信号。"""

    spec = RuleSpec(
        id="limit_up_surge",
        name="涨停家数骤增",
        version="1.0.0",
        severity="medium",
        scope="market",
        status="watch",
        condition=(
            "当日封死涨停家数 ≥ mult 倍的前 window 日均值，且 ≥ min_count 家。"
            "涨停按价格规则复算。"
        ),
        why=(
            "涨停家数骤增代表赚钱效应扩散，是短线情绪回暖的确认。回放（1.5x / 20 家，"
            "75 天）显示触发后 3 日超额 +0.58%，按日聚类 t=1.30（样本每天至多一条，"
            "聚类与 iid 一致）。方向偏正面但强度有限，先以 watch 状态观察。"
        ),
        inputs=(
            {"dataset": "stock_daily", "fields": ["pre_close", "high", "close", "is_st"]},
        ),
        params={
            "window": {"type": "int", "default": 20, "min": 5, "max": 120},
            "mult": {"type": "float", "default": 1.5, "min": 1.0, "max": 20.0},
            "min_count": {"type": "int", "default": 20, "min": 1, "max": 2000},
        },
        as_of_rule="只统计 trade_date 当日及之前 window 个交易日的涨停家数。",
        evidence_fields=("limit_up_count", "baseline_count", "mult", "window"),
    )

    def scan(self, ctx: Any, trade_date: str, params: dict[str, Any]) -> list[AlertDraft]:
        window = params["window"]
        mult = params["mult"]
        floor = params["min_count"]
        counter = lambda d: ctx.market_limit_counts(d)[0]  # noqa: E731
        hit = _surge(ctx, trade_date, counter, window, mult, floor)
        if hit is None:
            return []
        today, base = hit
        return [
            AlertDraft(
                symbol=MARKET,
                evidence_key=f"up_surge_x{int(mult)}",
                reason=(
                    f"涨停 {today} 家，为前 {window} 日均值 {base:.1f} 家的 "
                    f"{today / base:.1f} 倍（阈值 {floor} 家）"
                ),
                evidence={
                    "limit_up_count": today,
                    "baseline_count": round(base, 2),
                    "mult": round(today / base, 2),
                    "window": window,
                    "market_mean_pct": ctx.market_mean_pct(trade_date),
                },
            )
        ]
