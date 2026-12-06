"""底部六阶（bottom_six）。

口径来源：``D:/codefile/Codex/ai-hub/docs/回测-底部六阶-2026-11-01.md`` 与
``backend/app/services/bottom_three.py`` 的六段式定义（只读理解，代码自行重写）。

阶段定义（D1 是背景条件，不单独输出）：
1. D1 长期下跌出清：前 60 日高点回撤 >= ``min_decline_pct``，且当前低点位于
   120 日区间的下半部（``bottom_position <= max_bottom_position``）。
2. D2 第一堆：止跌涨停或放量强势大阳（量比 >= ``first_vol_min``）。
3. D3 平台构筑：D2 之后至少 3 根日线，回踩不破第一堆低点。
4. D4 第二堆：平台整理后再次放量走强（量比 >= ``second_vol_min``），低点抬高。
5. D5 第三堆：收盘放量突破平台上沿 ``breakout_margin``，量比 >= ``third_vol_min``。
6. D6 结构完成：突破后至少 ``confirm_days`` 根日线站稳，收盘不破突破位
   ``confirm_tolerance``。

原回测结论：**结构识别有效，但作为收益信号未通过样本外验证**（D5/D6 测试期
20 日超额分别为 -5.67pp / -6.22pp）。因此本信号只输出结构阶段，``status='draft'``，
不声称可交易。

防未来函数：每只股票只取 ``trade_date`` 及之前的日线；平台、突破、站稳全部用
已收盘日 K 判定，不读取 ``trade_date`` 之后任何行。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from data.limits import limit_band_pct
from signals.base import Signal, SignalResult

DIRECTION_LONG = 1
MIN_BARS = 120
SCAN_DAYS = 180
STAGE_ORDER = {"D2": 2, "D3": 3, "D4": 4, "D5": 5, "D6": 6}
STAGE_LABEL = {
    "D2": "D2 第一堆",
    "D3": "D3 平台构筑",
    "D4": "D4 第二堆",
    "D5": "D5 第三堆突破",
    "D6": "D6 站稳确认",
}


@dataclass(frozen=True)
class _Prepared:
    date: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    gain: float
    vol_ratio: float


@dataclass(frozen=True)
class _Event:
    index: int
    date: str
    price: float
    gain: float
    vol_ratio: float
    event: str


@dataclass(frozen=True)
class _Structure:
    stage: str
    score: float
    d2: _Event
    first_low: float
    platform_low: float
    platform_high: float
    platform_days: int
    decline: float
    position: float
    d4: _Event | None = None
    d5: _Event | None = None
    breakout_level: float | None = None
    confirm_date: str | None = None


def _prepare(bars: Sequence[Any]) -> list[_Prepared]:
    clean: list[tuple[str, float, float, float, float, float]] = []
    for bar in bars:
        try:
            o = float(bar.open)
            h = float(bar.high)
            low = float(bar.low)
            c = float(bar.close)
            v = float(bar.volume)
        except (TypeError, ValueError):
            continue
        if min(o, h, low, c, v) <= 0:
            continue
        clean.append((bar.trade_date, o, h, low, c, v))

    prefix = [0.0]
    for row in clean:
        prefix.append(prefix[-1] + row[5])

    out: list[_Prepared] = []
    for i, (date, o, h, low, c, v) in enumerate(clean):
        gain = (c / clean[i - 1][4] - 1.0) * 100.0 if i else 0.0
        start = max(0, i - 10)
        count = i - start
        avg_vol = (prefix[i] - prefix[start]) / count if count else 0.0
        out.append(
            _Prepared(
                date=date,
                open=o,
                high=h,
                low=low,
                close=c,
                volume=v,
                gain=gain,
                vol_ratio=v / avg_vol if avg_vol > 0 else 0.0,
            )
        )
    return out


def _strong_event(
    bars: Sequence[_Prepared],
    i: int,
    *,
    band: float,
    strict_limit: bool,
    min_vol: float,
) -> _Event | None:
    if i <= 0:
        return None
    bar = bars[i]
    close_pos = (bar.close - bar.low) / (bar.high - bar.low) if bar.high > bar.low else 0.0
    is_limit = bar.gain >= band - 0.45
    strong_min = max(7.0, band * 0.7)
    is_strong = bar.gain >= strong_min and close_pos >= 0.6 and bar.vol_ratio >= max(min_vol, 1.8)
    if bar.vol_ratio < min_vol:
        return None
    if strict_limit:
        if not is_limit:
            return None
    elif not is_limit and not is_strong:
        return None
    return _Event(
        index=i,
        date=bar.date,
        price=bar.close,
        gain=bar.gain,
        vol_ratio=bar.vol_ratio,
        event="涨停" if is_limit else "强势大阳",
    )


def _bottom_context(
    bars: Sequence[_Prepared], d2: int, min_decline: float, max_position: float
) -> tuple[float, float] | None:
    if d2 < 60:
        return None
    prior_high = max(b.high for b in bars[d2 - 60 : d2])
    window = bars[max(0, d2 - 120) : min(len(bars), d2 + 4)]
    first_low = min(b.low for b in bars[d2 : min(len(bars), d2 + 4)])
    range_low = min(b.low for b in window)
    range_high = max(b.high for b in window)
    if prior_high <= 0:
        return None
    decline = (prior_high - first_low) / prior_high * 100.0
    position = (first_low - range_low) / (range_high - range_low) if range_high > range_low else 1.0
    position = min(1.0, max(0.0, position))
    if decline < min_decline or position > max_position:
        return None
    return decline, position


def _platform(bars: Sequence[_Prepared], start: int, end: int) -> tuple[float, float, float]:
    window = bars[start:end]
    if not window:
        return 0.0, 0.0, 0.0
    high = max(b.high for b in window)
    low = min(b.low for b in window)
    amp = (high - low) / low if low > 0 else 0.0
    return high, low, amp


def _score(
    *,
    decline: float,
    position: float,
    d2: _Event,
    platform_days: int,
    platform_amp: float,
    first_low: float,
    platform_low: float,
    d4: _Event | None,
    d5: _Event | None,
    breakout_margin: float | None,
    confirm_days: int | None,
) -> float:
    score = min(10.0, decline / 30.0 * 10.0)
    score += max(0.0, 5.0 * (1.0 - position / 0.45))
    score += min(5.0, max(0.0, d2.vol_ratio - 1.0) / 1.5 * 5.0)
    score += 5.0 if d2.event == "涨停" else 3.0
    score += 5.0
    score += min(8.0, platform_days / 20.0 * 8.0)
    score += max(0.0, 7.0 * (1.0 - platform_amp / 0.25))
    score += 5.0 if platform_low >= first_low * 0.98 else 0.0
    if d4:
        score += 8.0 + (4.0 if d4.event == "涨停" else 2.0)
        score += min(4.0, max(0.0, d4.vol_ratio - 1.0) * 4.0) + 4.0
    if d5:
        score += 8.0
        score += min(4.0, max(0.0, d5.vol_ratio - 1.0) * 2.0)
        score += min(4.0, max(0.0, (breakout_margin or 0.0) / 0.05 * 4.0)) + 4.0
    if confirm_days is not None:
        score += 6.0 + (4.0 if confirm_days >= 3 else 2.0)
    return min(100.0, score)


def _make(
    bars: Sequence[_Prepared],
    *,
    d2: int,
    d4: int | None,
    d5: int | None,
    decline: float,
    position: float,
    params: dict[str, Any],
    band: float,
    strict_limit: bool,
) -> _Structure | None:
    first = _strong_event(
        bars, d2, band=band, strict_limit=strict_limit, min_vol=params["first_vol_min"]
    )
    if first is None:
        return None
    first_low = min(b.low for b in bars[d2 : d2 + 4])
    latest = len(bars) - 1

    if d4 is None:
        p_start, p_end = min(d2 + 1, latest), latest
        high, low, amp = _platform(bars, p_start, p_end + 1)
        if high <= 0 or low <= 0:
            return None
        if any(b.low < first_low * 0.97 for b in bars[d2 + 1 :]):
            return None
        days = max(1, p_end - p_start + 1)
        if days > params["platform_max_days"]:
            return None
        stage = "D2" if latest - d2 < 3 else "D3"
        second = third = None
        breakout_level = breakout_margin = confirm_date = None
        hold_days = None
    else:
        second = _strong_event(
            bars, d4, band=band, strict_limit=strict_limit, min_vol=params["second_vol_min"]
        )
        if second is None:
            return None
        high, low, amp = _platform(bars, d2 + 1, d4)
        days = d4 - d2 - 1
        if (
            high <= 0
            or low <= 0
            or days < params["platform_min_days"]
            or days > params["platform_max_days"]
            or amp > params["platform_amp_max"]
            or low < first_low
            or bars[d4].low < first_low
        ):
            return None
        if latest - d4 > params["max_d4_age"]:
            return None

        third = breakout_level = breakout_margin = confirm_date = None
        hold_days = None
        if d5 is not None:
            third = _strong_event(
                bars, d5, band=band, strict_limit=strict_limit, min_vol=params["third_vol_min"]
            )
            if third is None:
                bar = bars[d5]
                close_pos = (
                    (bar.close - bar.low) / (bar.high - bar.low) if bar.high > bar.low else 0.0
                )
                level = max(b.high for b in bars[d2 + 1 : d5])
                if (
                    bar.gain >= 4.0
                    and bar.vol_ratio >= params["third_vol_min"]
                    and close_pos >= 0.55
                    and bar.close >= level * (1.0 + params["breakout_margin"])
                ):
                    third = _Event(d5, bar.date, bar.close, bar.gain, bar.vol_ratio, "放量突破")
            if third is None:
                return None
            if latest - d5 > params["max_breakout_age"]:
                return None
            breakout_level = max(b.high for b in bars[d2 + 1 : d5])
            close = bars[d5].close
            if close < breakout_level * (1.0 + params["breakout_margin"]):
                return None
            breakout_margin = close / breakout_level - 1.0
            post = bars[d5 + 1 :]
            tol = params["confirm_tolerance"]
            if any(b.close < breakout_level * (1.0 - tol) for b in post):
                return None
            held = [b for b in post if b.close >= breakout_level * (1.0 - tol)]
            confirmed = (
                len(post) >= params["confirm_days"]
                and len(held) == len(post)
                and bars[-1].close >= breakout_level
            )
            if confirmed:
                confirm_date = bars[d5 + params["confirm_days"]].date
                hold_days = len(post)
                stage = "D6"
            else:
                stage = "D5"
        else:
            stage = "D4"

    score = _score(
        decline=decline,
        position=position,
        d2=first,
        platform_days=days,
        platform_amp=amp,
        first_low=first_low,
        platform_low=low,
        d4=second,
        d5=third,
        breakout_margin=breakout_margin,
        confirm_days=hold_days,
    )
    invalidation = (
        breakout_level * 0.98
        if breakout_level and stage in ("D5", "D6")
        else (low * 0.98 if second else first_low * 0.98)
    )
    if bars[-1].close < invalidation:
        return None
    return _Structure(
        stage=stage,
        score=score,
        d2=first,
        first_low=first_low,
        platform_low=low,
        platform_high=high,
        platform_days=days,
        decline=decline,
        position=position,
        d4=second,
        d5=third,
        breakout_level=breakout_level,
        confirm_date=confirm_date,
    )


def _judge(
    bars: Sequence[Any], *, band: float, strict_limit: bool, params: dict[str, Any]
) -> _Structure | None:
    clean = _prepare(bars)
    if len(clean) < MIN_BARS:
        return None
    latest = len(clean) - 1
    scan_start = max(60, latest - SCAN_DAYS)
    event_min_vol = min(
        params["first_vol_min"], params["second_vol_min"], params["third_vol_min"]
    )
    min_gain = min(7.0, band - 0.45)
    events: dict[int, _Event] = {}
    for i in range(scan_start, latest + 1):
        if clean[i].gain < min_gain:
            continue
        ev = _strong_event(
            clean, i, band=band, strict_limit=strict_limit, min_vol=event_min_vol
        )
        if ev is not None:
            events[i] = ev

    firsts = [i for i, ev in events.items() if ev.vol_ratio >= params["first_vol_min"]]
    best: _Structure | None = None
    for d2 in reversed(firsts):
        if d2 > latest - 2:
            continue
        ctx = _bottom_context(
            clean, d2, params["min_decline_pct"], params["max_bottom_position"]
        )
        if ctx is None:
            continue
        decline, position = ctx
        if any(b.low < events[d2].price * 0.80 for b in clean[d2 + 1 :]):
            continue
        first_low = min(b.low for b in clean[d2 : d2 + 4])
        seconds = [
            i
            for i, ev in events.items()
            if d2 + params["platform_min_days"] + 1 <= i < latest
            and ev.vol_ratio >= params["second_vol_min"]
            and clean[i].low >= first_low
        ]
        if not seconds:
            hit = _make(
                clean, d2=d2, d4=None, d5=None, decline=decline, position=position,
                params=params, band=band, strict_limit=strict_limit,
            )
            if hit and (best is None or _rank(hit) > _rank(best)):
                best = hit
            continue
        for d4 in reversed(seconds):
            d4_hit = _make(
                clean, d2=d2, d4=d4, d5=None, decline=decline, position=position,
                params=params, band=band, strict_limit=strict_limit,
            )
            if d4_hit is None:
                continue
            if best is None or _rank(d4_hit) > _rank(best):
                best = d4_hit
            for d5 in range(latest, d4, -1):
                if clean[d5].gain < 4.0 or clean[d5].vol_ratio < params["third_vol_min"]:
                    continue
                hit = _make(
                    clean, d2=d2, d4=d4, d5=d5, decline=decline, position=position,
                    params=params, band=band, strict_limit=strict_limit,
                )
                if hit is None:
                    continue
                if hit.stage == "D6":
                    return hit
                if _rank(hit) > _rank(best):
                    best = hit
    return best


def _rank(s: _Structure) -> tuple[int, float, str]:
    return STAGE_ORDER[s.stage], s.score, s.d2.date


class BottomSix(Signal):
    id = "bottom_six"
    name = "底部六阶"
    version = "0.1.0"
    inputs = [
        {
            "dataset": "stock_daily",
            "fields": ["open", "high", "low", "close", "volume", "pct_chg", "is_st"],
        },
    ]
    params = {
        "min_decline_pct": {"type": "float", "default": 20.0, "min": 0.0, "max": 100.0},
        "max_bottom_position": {"type": "float", "default": 0.45, "min": 0.0, "max": 1.0},
        "first_vol_min": {"type": "float", "default": 1.4, "min": 0.0, "max": 20.0},
        "second_vol_min": {"type": "float", "default": 1.1, "min": 0.0, "max": 20.0},
        "third_vol_min": {"type": "float", "default": 1.5, "min": 0.0, "max": 20.0},
        "platform_min_days": {"type": "int", "default": 3, "min": 1, "max": 250},
        "platform_max_days": {"type": "int", "default": 60, "min": 2, "max": 500},
        "platform_amp_max": {"type": "float", "default": 0.25, "min": 0.0, "max": 2.0},
        "breakout_margin": {"type": "float", "default": 0.015, "min": 0.0, "max": 1.0},
        "confirm_days": {"type": "int", "default": 2, "min": 1, "max": 30},
        "confirm_tolerance": {"type": "float", "default": 0.02, "min": 0.0, "max": 1.0},
        "max_d4_age": {"type": "int", "default": 90, "min": 1, "max": 250},
        "max_breakout_age": {"type": "int", "default": 60, "min": 1, "max": 250},
        "strict_limit": {"type": "bool", "default": False},
        "exclude_st": {"type": "bool", "default": True},
        "min_stage": {"type": "str", "default": "D2", "choices": ["D2", "D3", "D4", "D5", "D6"]},
    }
    as_of_rule = (
        "每只股票只取 trade_date 及之前的日线；第一堆背景、平台、突破与站稳判定"
        "全部使用已收盘日 K，不引用 trade_date 之后的任何行。"
    )
    output = {
        "direction": "1",
        "score": "结构完整度评分（0..100）除以 100，截断到 0..1",
        "reason": "阶段、第一堆日、平台区间与高低点、突破位、回撤与底部位置",
    }
    sample_gate = MIN_BARS
    status = "draft"

    def evaluate(
        self, view: Any, trade_date: str, params: dict[str, Any]
    ) -> tuple[list[SignalResult], dict[str, Any]]:
        calendar = view.calendar()
        if not calendar or calendar[-1] != trade_date:
            return [], {"status": "no_data", "reason": f"{trade_date} 无日线数据"}
        ti = calendar.index(trade_date)
        start = calendar[max(0, ti - 260)]
        window = view.bars_window(start, trade_date)
        if not window:
            return [], {"status": "no_data", "reason": "窗口内无日线"}

        min_stage = params["min_stage"]
        floor = STAGE_ORDER[min_stage]
        skipped = {"insufficient_history": 0, "st": 0, "no_structure": 0, "below_min_stage": 0}
        results: list[SignalResult] = []

        for code, bars in window.items():
            if not bars or bars[-1].trade_date != trade_date:
                continue
            if len(bars) < MIN_BARS:
                skipped["insufficient_history"] += 1
                continue
            if params["exclude_st"] and view.is_st(code, trade_date):
                skipped["st"] += 1
                continue
            is_st = bool(view.is_st(code, trade_date))
            band = limit_band_pct(code, is_st, trade_date)
            structure = _judge(
                bars, band=band, strict_limit=params["strict_limit"], params=params
            )
            if structure is None:
                skipped["no_structure"] += 1
                continue
            if STAGE_ORDER[structure.stage] < floor:
                skipped["below_min_stage"] += 1
                continue
            bits = [
                f"{STAGE_LABEL[structure.stage]}",
                f"第一堆{structure.d2.date}({structure.d2.event})",
                f"平台{structure.platform_low:.2f}~{structure.platform_high:.2f}"
                f"/{structure.platform_days}日",
                f"回撤{structure.decline:.1f}%/底部位置{structure.position * 100:.0f}%",
            ]
            if structure.d5 is not None:
                bits.append(f"突破{structure.d5.date}@{structure.breakout_level:.2f}")
            if structure.confirm_date:
                bits.append(f"站稳{structure.confirm_date}")
            results.append(
                SignalResult(
                    code=code,
                    trade_date=trade_date,
                    direction=DIRECTION_LONG,
                    score=round(min(1.0, structure.score / 100.0), 4),
                    reason="，".join(bits),
                )
            )

        meta: dict[str, Any] = {
            "min_stage": min_stage,
            "strict_limit": params["strict_limit"],
            "exclude_st": params["exclude_st"],
            "st_source": view.aux.source_for(trade_date),
            "scanned": len(window),
            "skipped": skipped,
            "backtest_conclusion": (
                "原回测：结构识别有效，样本外收益未通过（D5/D6 20日超额约 -5.7pp/-6.2pp），"
                "本信号只描述结构阶段"
            ),
        }
        if view.aux.st_source == "none":
            meta["warning"] = "无 ST 数据源，exclude_st 实际未生效"
        return results, meta


def signal() -> BottomSix:
    return BottomSix()
