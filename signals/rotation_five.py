"""轮动主线五维（rotation_five）。

口径来源：``D:/codefile/Codex/ai-hub/docs/轮动主线五维-回测报告-20261029.md`` 与
``backend/tools/backtest_rotation_five.py`` 的维度定义（只读理解，代码自行重写）。

五个维度（板块口径 = ``stock_industry`` 的同花顺一级行业）：
1. 持续性 ``persist``：近 5 日涨停家数 − 前 5 日涨停家数；
2. 资金承接 ``fund``：近 5 日板块主力净流入 / 成交额（``close * volume`` 代理），
   成员均值；
3. 板块强度 ``strength``：板块等权 5 日涨幅（%）+ 今日涨停家数 × 0.5；
4. 梯队完整 ``ladder``：今日板块内涨停股的最高连板数；
5. 环境配合 ``env``：全市场当日上涨家数占比（市场级，同日所有板块同值，
   **不参与横截面排序**）。

组合分 = 前四维当日横截面百分位按 25/25/20/15 归一权重加权；环境单独输出在 meta。

原回测结论：**五维加权评分在本库数据上不成立**（组合分 5 日超额 +0.02%、
10 日转负 -0.08%，分年符号翻转）。因此本信号只做板块强弱排序，
``direction`` 恒为 0（不构成方向判断），``status='draft'``。

与原始实现的差异（数据源不同，不是口径漂移）：
- 原回测用 707 个板块（含概念）；本仓库只有 ``stock_industry`` 的 90 个一级行业，
  故本信号在行业层面计算，meta 标 ``scope=industry``。
- 原回测用新浪 ``net_ratio_mean`` 净占比；本仓库 ``fund_flow`` 只有
  ``main_net_inflow``，用 ``main_net_inflow / (close * volume)`` 作占比代理。

防未来函数：只取 ``trade_date`` 及之前的日线、涨停池与资金流；窗口内的
「前 5 日」「前 10 日」均不含 ``trade_date`` 之后的数据。
"""
from __future__ import annotations

from typing import Any, Sequence

from signals.base import Signal, SignalResult

DIRECTION_NEUTRAL = 0
LOOKBACK_DAYS = 30
DEFAULT_WEIGHTS = {"persist": 0.25, "fund": 0.25, "strength": 0.20, "ladder": 0.15}
DIM_LABEL = {
    "persist": "持续性",
    "fund": "资金承接",
    "strength": "板块强度",
    "ladder": "梯队完整",
}


def _pct_rank(values: Sequence[float]) -> list[float]:
    """百分位（0..1，并列取平均位次）；少于 2 个样本全给 0.5。"""
    n = len(values)
    if n < 2:
        return [0.5] * n
    order = sorted(range(n), key=lambda i: values[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2.0 / (n - 1)
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


class RotationFive(Signal):
    id = "rotation_five"
    name = "轮动主线五维"
    version = "0.1.0"
    inputs = [
        {
            "dataset": "stock_daily",
            "fields": ["close", "pre_close", "volume", "pct_chg"],
        },
        {"dataset": "limit_up_pool", "fields": ["code", "trade_date", "board_count"]},
        {"dataset": "fund_flow", "fields": ["code", "trade_date", "main_net_inflow"]},
        {"dataset": "stock_industry", "fields": ["code", "sector_code"]},
    ]
    params = {
        "top_n": {"type": "int", "default": 5, "min": 1, "max": 50},
        "min_members": {"type": "int", "default": 5, "min": 1, "max": 100},
        "persist_days": {"type": "int", "default": 5, "min": 1, "max": 20},
        "strength_days": {"type": "int", "default": 5, "min": 1, "max": 20},
        "fund_days": {"type": "int", "default": 5, "min": 1, "max": 20},
    }
    as_of_rule = (
        "只取 trade_date 及之前的日线、涨停池与资金流；前 5 日/前 10 日窗口"
        "全部落在 trade_date 及之前，不引用之后的数据。"
    )
    output = {
        "direction": "0",
        "score": "组合分横截面百分位（0..1），越高越强",
        "reason": "四维原始值、横截面分位、环境配合值",
    }
    sample_gate = LOOKBACK_DAYS
    status = "draft"

    def evaluate(
        self, view: Any, trade_date: str, params: dict[str, Any]
    ) -> tuple[list[SignalResult], dict[str, Any]]:
        if not view.aux.has_industry:
            return [], {
                "status": "no_data",
                "reason": "无行业映射（stock_industry），轮动主线无法计算",
                "industry_source": view.aux.industry_source,
            }
        calendar = view.calendar()
        if not calendar or calendar[-1] != trade_date:
            return [], {"status": "no_data", "reason": f"{trade_date} 无日线数据"}

        ti = calendar.index(trade_date)
        start = calendar[max(0, ti - LOOKBACK_DAYS + 1)]
        window = view.bars_window(start, trade_date)
        if not window:
            return [], {"status": "no_data", "reason": "窗口内无日线"}

        days = [d for d in calendar if start <= d <= trade_date]
        if len(days) < params["persist_days"] * 2 + 1:
            return [], {
                "status": "no_data",
                "reason": f"交易日不足 {params['persist_days'] * 2 + 1} 天",
            }

        # ---- 成员与板块日收益（等权）
        sector_of: dict[str, str] = {}
        members: dict[str, list[str]] = {}
        for code in window:
            sec = view.industry_of(code)
            if sec is None:
                continue
            sector_of[code] = sec
            members.setdefault(sec, []).append(code)

        daily_ret: dict[str, dict[str, float]] = {}
        for code, bars in window.items():
            prev = None
            per: dict[str, float] = {}
            for bar in bars:
                if prev is not None and prev > 0 and bar.close is not None:
                    per[bar.trade_date] = bar.close / prev - 1.0
                prev = bar.close
            daily_ret[code] = per

        idx: dict[str, dict[str, float]] = {}
        for sec, codes in members.items():
            if len(codes) < params["min_members"]:
                continue
            level = 1.0
            hist: dict[str, float] = {}
            for d in days:
                rets = [
                    daily_ret[c][d] for c in codes if d in daily_ret.get(c, {})
                ]
                if len(rets) < params["min_members"]:
                    continue
                level *= 1.0 + sum(rets) / len(rets)
                hist[d] = level
            idx[sec] = hist

        # ---- 涨停家数（按日按板块）与今日最高板
        zt_by_day: dict[str, dict[str, int]] = {}
        board_today: dict[str, int] = {}
        pool_rows = view.limit_up_rows(start, trade_date)
        for row in pool_rows:
            sec = sector_of.get(row.code) or view.industry_of(row.code)
            if sec is None:
                continue
            zt_by_day.setdefault(sec, {})
            zt_by_day[sec][row.trade_date] = zt_by_day[sec].get(row.trade_date, 0) + 1
            if row.trade_date == trade_date and row.board_count is not None:
                board_today[sec] = max(board_today.get(sec, 0), row.board_count)

        # ---- 资金流（近 fund_days 日 main_net_inflow / 成交额）
        fund_fn = getattr(view, "fund_flow_window", None)
        fund_map: dict[str, dict[str, float]] = {}
        if callable(fund_fn):
            try:
                fund_map = fund_fn(start, trade_date)
            except Exception:  # noqa: BLE001 - 资金流不可用时不阻断其余四维
                fund_map = {}

        fund_days = days[-(params["fund_days"] + 1) : -1] or days[:-1]
        amount_of: dict[str, dict[str, float]] = {}
        for code, bars in window.items():
            amount_of[code] = {
                b.trade_date: (b.close or 0.0) * (b.volume or 0.0) for b in bars
            }

        # ---- 环境配合（市场级）
        up = total = 0
        for code, bars in window.items():
            if not bars or bars[-1].trade_date != trade_date:
                continue
            bar = bars[-1]
            if bar.pre_close is None or bar.pre_close <= 0 or bar.close is None:
                continue
            total += 1
            if bar.close > bar.pre_close:
                up += 1
        env = up / total if total else 0.0

        # ---- 四维原始值
        persist_days = params["persist_days"]
        strength_days = params["strength_days"]
        raw: dict[str, dict[str, float]] = {}
        for sec, hist in idx.items():
            if trade_date not in hist:
                continue
            recent = days[-(persist_days + 1) : -1]
            prior = days[-(2 * persist_days + 1) : -(persist_days + 1)]
            zt = zt_by_day.get(sec, {})
            persist = sum(zt.get(d, 0) for d in recent) - sum(zt.get(d, 0) for d in prior)

            base_days = [d for d in days if d in hist]
            if len(base_days) <= strength_days:
                continue
            base = hist[base_days[-strength_days - 1]]
            ret5 = hist[trade_date] / base - 1.0 if base > 0 else 0.0
            strength = ret5 * 100.0 + zt.get(trade_date, 0) * 0.5

            fund_ratio = None
            if fund_map:
                num = den = 0.0
                for code in members[sec]:
                    flow = fund_map.get(code, {})
                    amt = amount_of.get(code, {})
                    for d in fund_days:
                        if d in flow and amt.get(d, 0.0) > 0:
                            num += flow[d]
                            den += amt[d]
                if den > 0:
                    fund_ratio = num / den
            raw[sec] = {
                "persist": float(persist),
                "fund": float(fund_ratio) if fund_ratio is not None else 0.0,
                "strength": strength,
                "ladder": float(board_today.get(sec, 0)),
            }

        if len(raw) < 3:
            return [], {
                "status": "no_data",
                "reason": f"有效板块仅 {len(raw)} 个，不足以做横截面排序",
                "scope": "industry",
            }

        # ---- 横截面分位 + 组合分（环境不参与）
        sectors = sorted(raw)
        ranks: dict[str, dict[str, float]] = {sec: {} for sec in sectors}
        for dim in DEFAULT_WEIGHTS:
            values = [raw[sec][dim] for sec in sectors]
            for sec, r in zip(sectors, _pct_rank(values)):
                ranks[sec][dim] = r
        composite = {
            sec: sum(DEFAULT_WEIGHTS[d] * ranks[sec][d] for d in DEFAULT_WEIGHTS)
            for sec in sectors
        }

        ranked = sorted(sectors, key=lambda s: (-composite[s], s))[: params["top_n"]]
        results: list[SignalResult] = []
        for sec in ranked:
            bits = [
                f"{DIM_LABEL[d]}{raw[sec][d]:.2f}(分位{ranks[sec][d]:.2f})"
                for d in DEFAULT_WEIGHTS
            ]
            bits.append(f"环境{env * 100:.0f}%")
            results.append(
                SignalResult(
                    code=sec,
                    trade_date=trade_date,
                    direction=DIRECTION_NEUTRAL,
                    score=round(composite[sec], 4),
                    reason="，".join(bits),
                )
            )

        meta: dict[str, Any] = {
            "scope": "industry",
            "sectors": len(sectors),
            "members_total": sum(len(v) for v in members.values()),
            "env": round(env, 4),
            "weights": dict(DEFAULT_WEIGHTS),
            "fund_source": "fund_flow.main_net_inflow" if fund_map else "unavailable",
            "industry_source": view.aux.industry_source,
            "backtest_conclusion": (
                "原回测：五维加权不成立（组合分 5 日超额 +0.02%、10 日 -0.08%，"
                "分年符号翻转），本信号只做板块强弱排序"
            ),
        }
        if not fund_map:
            meta["warning_fund"] = "资金流不可用，资金承接维度按 0 参与排序"
        return results, meta


def signal() -> RotationFive:
    return RotationFive()
