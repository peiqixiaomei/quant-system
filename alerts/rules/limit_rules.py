"""涨停/连板相关规则。

涨停判定不依赖数据源的 ``is_limit_up`` 标记（回填期该列有缺口），
统一按「前收 × (1+涨跌幅上限) 四舍五入到分」复算，ST 用当日 ``is_st``。
"""
from __future__ import annotations

from typing import Any

from alerts.base import AlertDraft, Rule, RuleSpec
from alerts.context import Bar, limit_up_price, sealed_up, touched_up
from alerts.indicators import gain


def _window(ctx: Any, code: str, trade_date: str, n: int) -> list[Bar]:
    return ctx.recent(code, trade_date, n)


class HighPositionZhaban(Rule):
    """高位炸板：累计涨幅已大，当日触板未封（情绪见顶的早期证据）。"""

    spec = RuleSpec(
        id="high_position_zhaban",
        name="高位炸板",
        version="1.0.0",
        severity="high",
        scope="symbol",
        condition=(
            "当日最高价触及涨停价但收盘未封板（炸板），且此前 lookback 个交易日"
            "复权收盘涨幅 ≥ gain_pct%。"
        ),
        why=(
            "炸板说明封单被砸开、接力资金撤退。在已有较大涨幅的位置出现，"
            "往往是短线情绪见顶的第一手证据；回放（20 日涨幅 ≥40%）显示触发后"
            "1/3/5 日超额收益 -1.33%/-2.27%/-2.71%（按日聚类 t = -6.52/-5.91/-5.17），"
            "用于持仓减仓与追高回避。"
        ),
        inputs=(
            {
                "dataset": "stock_daily",
                "fields": [
                    "open", "high", "low", "close", "pre_close", "turnover",
                    "adj_factor", "is_st",
                ],
            },
        ),
        params={
            "lookback": {"type": "int", "default": 20, "min": 5, "max": 120},
            "gain_pct": {"type": "float", "default": 40.0, "min": 0.0, "max": 500.0},
        },
        as_of_rule=(
            "只用 trade_date 当日及之前的日线；涨幅按截至当日的复权收盘计算，"
            "不引用之后的价格。"
        ),
        evidence_fields=("gain_lookback", "high", "close", "limit_up_price", "turnover"),
    )

    def scan(self, ctx: Any, trade_date: str, params: dict[str, Any]) -> list[AlertDraft]:
        lookback = params["lookback"]
        threshold = params["gain_pct"] / 100.0
        out: list[AlertDraft] = []
        for bar in ctx.bars(trade_date):
            if bar.high is None or bar.close is None:
                continue
            if not touched_up(bar) or sealed_up(bar):
                continue
            window = _window(ctx, bar.code, trade_date, lookback + 1)
            idx = len(window) - 1
            if idx < lookback:
                continue
            g = gain(window, idx, lookback)
            if g is None or g < threshold:
                continue
            lp = limit_up_price(bar)
            out.append(
                AlertDraft(
                    symbol=bar.code,
                    evidence_key="touch_not_seal",
                    reason=(
                        f"触板未封（炸板），前 {lookback} 日累计涨幅 {g * 100:.1f}%"
                        f"（阈值 {threshold * 100:.0f}%）"
                    ),
                    evidence={
                        "gain_lookback": round(g, 4),
                        "lookback": lookback,
                        "high": bar.high,
                        "close": bar.close,
                        "limit_up_price": lp,
                        "turnover": bar.turnover,
                        "pct_chg": bar.pct_chg,
                    },
                )
            )
        return out


class StreakHeightFirst(Rule):
    """连板高度首达：全市场情绪标尺，不是可直接执行的买点。"""

    spec = RuleSpec(
        id="streak_height_first",
        name="连板高度首达",
        version="1.0.0",
        severity="info",
        scope="symbol",
        status="watch",
        condition=(
            "个股连续封板天数首次达到 min_streak 板（此前 lookback 个交易日内"
            "从未达到过该高度）。"
        ),
        why=(
            "连板高度是短线情绪的温度计：高度打开后，接力资金的风险偏好上升，"
            "题材扩散概率变大。回放显示触发当日收盘到次日收盘超额 +2.53%"
            "（按日聚类 t=6.50），但**次日开盘买入后超额基本消失**（3 日超额 +0.38%，"
            "t=0.37），因此只作为情绪观察与持仓管理参考，不当作可执行买点（status=watch）。"
        ),
        inputs=(
            {"dataset": "stock_daily", "fields": ["close", "pre_close", "high", "low", "is_st"]},
        ),
        params={
            "min_streak": {"type": "int", "default": 5, "min": 2, "max": 30},
            "lookback": {"type": "int", "default": 20, "min": 5, "max": 120},
        },
        as_of_rule="连板数只用 trade_date 及之前已收盘的日线复算，不含未来数据。",
        evidence_fields=("board_count", "max_prior_streak", "close", "limit_up_price"),
    )

    def scan(self, ctx: Any, trade_date: str, params: dict[str, Any]) -> list[AlertDraft]:
        min_streak = params["min_streak"]
        lookback = params["lookback"]
        span = lookback + min_streak + 1
        out: list[AlertDraft] = []
        for bar in ctx.bars(trade_date):
            if bar.close is None:
                continue
            window = _window(ctx, bar.code, trade_date, span)
            if len(window) < min_streak:
                continue
            # 当日收盘的连板数
            streak = 0
            for b in reversed(window):
                if sealed_up(b):
                    streak += 1
                else:
                    break
            if streak != min_streak:
                continue
            prior = window[:-1][-lookback:]
            max_prior = 0
            run = 0
            for b in prior:
                run = run + 1 if sealed_up(b) else 0
                max_prior = max(max_prior, run)
            if max_prior >= min_streak:
                continue
            lp = limit_up_price(bar)
            out.append(
                AlertDraft(
                    symbol=bar.code,
                    evidence_key=f"streak_{min_streak}",
                    reason=(
                        f"连板高度首达 {streak} 板（前 {lookback} 个交易日最高 {max_prior} 板）"
                    ),
                    evidence={
                        "board_count": streak,
                        "max_prior_streak": max_prior,
                        "lookback": lookback,
                        "close": bar.close,
                        "limit_up_price": lp,
                    },
                )
            )
        return out
