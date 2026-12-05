"""换手 / ST 状态变化规则。"""
from __future__ import annotations

from typing import Any

from alerts.base import AlertDraft, Rule, RuleSpec
from alerts.indicators import mean


class AbnormalTurnover(Rule):
    """异常换手：换手率相对自身基线暴涨，通常是分歧/派发而非启动。"""

    spec = RuleSpec(
        id="abnormal_turnover",
        name="异常换手",
        version="1.0.0",
        severity="medium",
        scope="symbol",
        condition=(
            "当日换手率 ≥ mult 倍的前 window 日均换手率，且当日换手率 ≥ min_turnover%。"
        ),
        why=(
            "换手突然放大到自身基线的数倍，说明筹码在极短时间内大规模换手。"
            "回放（8x / 15%）显示触发后 1/3/5 日超额收益 -1.41%/-3.13%/-4.52%，"
            "按日聚类 t = -4.66/-5.94/-7.74，显著跑输市场，适合作为持仓风险提示"
            "与追高过滤条件，而非买入信号。"
        ),
        inputs=(
            {"dataset": "stock_daily", "fields": ["turnover"]},
        ),
        params={
            "window": {"type": "int", "default": 20, "min": 5, "max": 120},
            "mult": {"type": "float", "default": 8.0, "min": 1.0, "max": 50.0},
            "min_turnover": {"type": "float", "default": 15.0, "min": 0.0, "max": 100.0},
        },
        as_of_rule="换手率基线只用 trade_date 之前 window 个交易日，当日只取当日换手。",
        evidence_fields=("turnover", "baseline_turnover", "mult", "window"),
    )

    def scan(self, ctx: Any, trade_date: str, params: dict[str, Any]) -> list[AlertDraft]:
        window = params["window"]
        mult = params["mult"]
        floor = params["min_turnover"]
        out: list[AlertDraft] = []
        for bar in ctx.bars(trade_date):
            if bar.turnover is None:
                continue
            if bar.turnover < floor:
                continue
            prior = ctx.prior_bars(bar.code, trade_date, window)
            if len(prior) < window:
                continue
            base = mean([b.turnover for b in prior])
            if base is None or base <= 0 or bar.turnover < mult * base:
                continue
            out.append(
                AlertDraft(
                    symbol=bar.code,
                    evidence_key=f"turnover_x{int(mult)}",
                    reason=(
                        f"换手率 {bar.turnover:.2f}%，为前 {window} 日均值 "
                        f"{base:.2f}% 的 {bar.turnover / base:.1f} 倍"
                    ),
                    evidence={
                        "turnover": round(bar.turnover, 4),
                        "baseline_turnover": round(base, 4),
                        "mult": round(bar.turnover / base, 2),
                        "window": window,
                        "pct_chg": bar.pct_chg,
                    },
                )
            )
        return out


def _st_switch(ctx: Any, trade_date: str, want_st: bool) -> list[AlertDraft]:
    """收集 is_st 从 not want_st 切到 want_st 的个股。"""
    out: list[AlertDraft] = []
    for bar in ctx.bars(trade_date):
        if bar.is_st is None or bool(bar.is_st) != want_st:
            continue
        prev = ctx.previous(bar.code, trade_date, 1)
        if prev is None or prev.is_st is None:
            continue
        if bool(prev.is_st) == want_st:
            continue
        direction = "戴帽" if want_st else "摘帽"
        out.append(
            AlertDraft(
                symbol=bar.code,
                evidence_key=f"st_{'to' if want_st else 'from'}",
                reason=(
                    f"ST 状态切换：{direction}（{prev.trade_date} is_st={int(prev.is_st)}"
                    f" → {trade_date} is_st={int(bar.is_st)}）"
                ),
                evidence={
                    "from_st": bool(prev.is_st),
                    "to_st": bool(bar.is_st),
                    "prev_trade_date": prev.trade_date,
                    "pct_chg": bar.pct_chg,
                },
            )
        )
    return out


class StDesignation(Rule):
    """ST 戴帽：风险状态恶化，负面信号中最强的一类。"""

    spec = RuleSpec(
        id="st_designation",
        name="ST 戴帽",
        version="1.0.0",
        severity="high",
        scope="symbol",
        condition="个股 is_st 由 0 变为 1（相对上一交易日）；is_st 缺失的交易日不判定。",
        why=(
            "戴帽后涨跌幅从 10% 缩到 5%，被动指数与机构资金强制退出，流动性骤降。"
            "回放（2024-01~2026-12）触发后 1/3/5 日超额收益 -3.74%/-8.00%/-8.86%，"
            "按日聚类 t = -7.50/-4.96/-3.39（iid t 为 -12.10/-9.63/-7.24，聚类后缩水"
            "但仍显著），三个持有期全部在 1% 水平显著，持仓必须复核。"
        ),
        inputs=({"dataset": "stock_daily", "fields": ["is_st"]},),
        params={},
        as_of_rule="只比较 trade_date 与其前一交易日的 is_st，均为当日收盘后落库值。",
        evidence_fields=("from_st", "to_st", "prev_trade_date", "pct_chg"),
    )

    def scan(self, ctx: Any, trade_date: str, params: dict[str, Any]) -> list[AlertDraft]:
        return _st_switch(ctx, trade_date, want_st=True)


class StRemoval(Rule):
    """ST 摘帽：风险解除，样本少且统计不显著，仅作复核提示。"""

    spec = RuleSpec(
        id="st_removal",
        name="ST 摘帽",
        version="1.0.0",
        severity="medium",
        scope="symbol",
        status="watch",
        condition="个股 is_st 由 1 变为 0（相对上一交易日）；is_st 缺失的交易日不判定。",
        why=(
            "摘帽恢复 10% 涨跌幅，理论上利于资金回流，但回放样本 92 次、"
            "1/3/5 日超额 +0.77%/+1.54%/+0.86%（聚类 t = 0.88/1.09/0.58，不显著），"
            "更像事件驱动的短期波动而非稳定超额，保留为观察级提示（status=watch）。"
        ),
        inputs=({"dataset": "stock_daily", "fields": ["is_st"]},),
        params={},
        as_of_rule="只比较 trade_date 与其前一交易日的 is_st，均为当日收盘后落库值。",
        evidence_fields=("from_st", "to_st", "prev_trade_date", "pct_chg"),
    )

    def scan(self, ctx: Any, trade_date: str, params: dict[str, Any]) -> list[AlertDraft]:
        return _st_switch(ctx, trade_date, want_st=False)
