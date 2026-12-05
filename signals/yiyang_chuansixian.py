"""一阳穿四线（yiyang_chuansixian）。

口径来源：``D:/codefile/Codex/ai-hub/docs/回测-一阳穿四线-2026-10-27.md``（只抄口径，不抄代码）。

原文档结论：**不成立**（核心四条全过的票，之后 20 个交易日跑输同日等权约 1.2pp，
四个年份全负）。本实现如实实现，``status='draft'``，不声称有效。

核心四条（全过才命中）：
1. 一阳穿四线：``close > max(MA5, MA10, MA20, MA60)``，**均线含当日收盘**；
2. 低位起爆：``open < min(MA5, MA10, MA20, MA60)``，**均线含当日收盘**；
3. 倍量突击：``volume / 前5日均量 >= 1.5``，**均量不含当日**（前 5 个交易日）；
4. 实体大阳：``(close - open) / open >= 5%``。

进阶三条（``advanced=True`` 时三条全过）：
- 趋势向好：前一交易日 ``MA20 > MA60``；
- 横盘突破：前 10 日（不含当日）振幅 ≤ 20%，振幅 = ``(max(high)-min(low))/min(low)``；
- 创出新高：当日 ``high > 前 30 日最高``（不含当日）。

排雷（``exclude_st`` / ``min_listed_days`` / ``min_float_mv`` / ``max_turnover``）：
- 剔除 ST：无 ST 数据源时无法剔除，meta 标注；
- 上市不足 120 日：库里无上市日期，用「截至当日的日线根数 >= 120」作代理判据
  （与原回测脚本同口径，前 6 个月偏严）；
- 停牌：无日线的票不参与；
- 流通市值 > 20 亿：``volume * close / turnover * 100`` 反算（turnover 单位 %，
  volume 单位股），与原文档同法；turnover 缺失时该条无法判，跳过该条并计数；
- 换手率 ≤ 30%。

防未来函数：所有窗口只到 ``trade_date``；「前 N 日」均不含当日，定义见 README。
"""
from __future__ import annotations

from typing import Any

from signals.base import Bar, Signal, SignalResult

DIRECTION_LONG = 1


def _ma(closes: list[float], end: int, window: int) -> float | None:
    start = end - window + 1
    if start < 0:
        return None
    return sum(closes[start : end + 1]) / window


class YiyangChuansixian(Signal):
    id = "yiyang_chuansixian"
    name = "一阳穿四线"
    version = "0.1.0"
    inputs = [
        {
            "dataset": "stock_daily",
            "fields": ["open", "high", "low", "close", "volume", "turnover", "is_limit_down"],
        },
    ]
    params = {
        "advanced": {"type": "bool", "default": False},
        "exclude_st": {"type": "bool", "default": True},
        "min_listed_days": {"type": "int", "default": 120, "min": 0, "max": 2000},
        "min_float_mv": {"type": "float", "default": 2_000_000_000.0, "min": 0.0},
        "max_turnover": {"type": "float", "default": 30.0, "min": 0.0, "max": 100.0},
        "vol_ratio": {"type": "float", "default": 1.5, "min": 0.0},
        "body_pct": {"type": "float", "default": 0.05, "min": 0.0, "max": 1.0},
    }
    as_of_rule = (
        "MA 与当日 high/low/volume 只用 trade_date 当日及之前的数据；"
        "「前5日均量」「前10日振幅」「前30日最高」「前一日MA」均不含当日。"
    )
    output = {
        "direction": "1",
        "score": "量比与实体强度的归一化均值，截断到 0..1",
        "reason": "量比、实体涨幅、四均线值、进阶开关状态",
    }
    sample_gate = 120
    status = "draft"

    def evaluate(
        self, view: Any, trade_date: str, params: dict[str, Any]
    ) -> tuple[list[SignalResult], dict[str, Any]]:
        bars_on = view.bars_on(trade_date)
        if not bars_on:
            return [], {"status": "no_data", "reason": f"{trade_date} 无日线数据"}

        advanced = params["advanced"]
        exclude_st = params["exclude_st"]
        min_listed = params["min_listed_days"]
        min_mv = params["min_float_mv"]
        max_turnover = params["max_turnover"]
        vol_ratio = params["vol_ratio"]
        body_pct = params["body_pct"]

        # 一次取窗口内全部日线，按 code 分组。
        cal = view.calendar()
        ti = cal.index(trade_date)
        need = 61 + 30 + 10 + 2  # MA60 + 前30 + 前10 + 前一日
        start = cal[max(0, ti - need)]
        window = view.bars_window(start, trade_date)

        counts = view.bar_counts(trade_date)
        skipped = {
            "insufficient_history": 0,
            "st": 0,
            "listed_too_short": 0,
            "no_float_mv": 0,
            "float_mv_too_small": 0,
            "turnover_too_high": 0,
            "core_fail": 0,
            "advanced_fail": 0,
        }
        results: list[SignalResult] = []

        for code, bars in window.items():
            if not bars or bars[-1].trade_date != trade_date:
                continue  # 停牌/当日无日线
            if counts.get(code, 0) < min_listed:
                skipped["listed_too_short"] += 1
                continue
            if exclude_st and view.is_st(code, trade_date):
                skipped["st"] += 1
                continue

            closes = [b.close for b in bars]
            highs = [b.high for b in bars]
            lows = [b.low for b in bars]
            volumes = [b.volume for b in bars]
            if any(v is None for v in closes):
                skipped["insufficient_history"] += 1
                continue
            n = len(bars) - 1
            if n < 60:
                skipped["insufficient_history"] += 1
                continue
            today = bars[n]

            ma5 = _ma(closes, n, 5)
            ma10 = _ma(closes, n, 10)
            ma20 = _ma(closes, n, 20)
            ma60 = _ma(closes, n, 60)
            if None in (ma5, ma10, ma20, ma60):
                skipped["insufficient_history"] += 1
                continue
            mas = [ma5, ma10, ma20, ma60]

            o, c, h = today.open, today.close, today.high
            if o is None or c is None or h is None or o <= 0:
                skipped["insufficient_history"] += 1
                continue

            # 前 5 日均量（不含当日）
            if n < 5 or any(v is None for v in volumes[n - 5 : n]):
                skipped["insufficient_history"] += 1
                continue
            prev5_vol = sum(volumes[n - 5 : n]) / 5
            if prev5_vol <= 0:
                skipped["insufficient_history"] += 1
                continue
            vol_ratio_today = (today.volume or 0) / prev5_vol

            cond_cross = c > max(mas)
            cond_low = o < min(mas)
            cond_vol = vol_ratio_today >= vol_ratio
            cond_body = (c - o) / o >= body_pct
            if not (cond_cross and cond_low and cond_vol and cond_body):
                skipped["core_fail"] += 1
                continue

            # 排雷：流通市值（turnover 缺失则跳过该条）
            mv_note = ""
            if min_mv > 0:
                turnover = today.turnover
                if turnover is None or turnover <= 0:
                    skipped["no_float_mv"] += 1
                else:
                    float_mv = (today.volume or 0) * c * 100 / turnover
                    if float_mv <= min_mv:
                        skipped["float_mv_too_small"] += 1
                        continue
                    mv_note = f"，流通市值{float_mv / 1e8:.1f}亿"
            if today.turnover is not None and today.turnover > max_turnover:
                skipped["turnover_too_high"] += 1
                continue

            # 进阶三条
            adv_bits: list[str] = []
            if advanced:
                prev_ma20 = _ma(closes, n - 1, 20)
                prev_ma60 = _ma(closes, n - 1, 60)
                trend = (
                    prev_ma20 is not None
                    and prev_ma60 is not None
                    and prev_ma20 > prev_ma60
                )
                if n < 10 or any(x is None for x in highs[n - 10 : n]) or any(
                    x is None for x in lows[n - 10 : n]
                ):
                    skipped["insufficient_history"] += 1
                    continue
                hi10 = max(highs[n - 10 : n])
                lo10 = min(lows[n - 10 : n])
                flat = lo10 > 0 and (hi10 - lo10) / lo10 <= 0.20
                if n < 30 or any(x is None for x in highs[n - 30 : n]):
                    skipped["insufficient_history"] += 1
                    continue
                new_high = h > max(highs[n - 30 : n])
                if not (trend and flat and new_high):
                    skipped["advanced_fail"] += 1
                    continue
                adv_bits = [
                    f"MA20>MA60={'是' if trend else '否'}",
                    f"10日振幅={((hi10 - lo10) / lo10 * 100):.1f}%",
                    f"新高={'是' if new_high else '否'}",
                ]

            body = (c - o) / o
            score = min(1.0, (min(vol_ratio_today, 3.0) / 3.0 + min(body, 0.10) / 0.10) / 2)
            reason = (
                f"穿四线(MA5={ma5:.2f}/MA10={ma10:.2f}/MA20={ma20:.2f}/MA60={ma60:.2f})，"
                f"开{o:.2f}/收{c:.2f}，实体{body * 100:.2f}%，量比{vol_ratio_today:.2f}"
                + mv_note
            )
            if adv_bits:
                reason += "；进阶:" + "/".join(adv_bits)
            results.append(
                SignalResult(
                    code=code,
                    trade_date=trade_date,
                    direction=DIRECTION_LONG,
                    score=round(score, 4),
                    reason=reason,
                )
            )

        meta: dict[str, Any] = {
            "advanced": advanced,
            "exclude_st": exclude_st,
            "min_listed_days": min_listed,
            "min_float_mv": min_mv,
            "max_turnover": max_turnover,
            "st_source": view.aux.source_for(trade_date),
            "st_snapshot_source": view.aux.st_snapshot_source,
            "scanned": len(window),
            "skipped": skipped,
            "backtest_conclusion": "原文档：不成立（20日跑输基准约1.2pp），本信号保持 draft",
        }
        if view.aux.st_source == "none":
            meta["warning"] = "无 ST 数据源，exclude_st 实际未生效"
        return results, meta


def signal() -> YiyangChuansixian:
    return YiyangChuansixian()
