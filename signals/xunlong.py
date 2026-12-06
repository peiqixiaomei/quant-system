"""寻龙主图（xunlong）。

口径来源：``D:/codefile/Codex/ai-hub/docs/通达信公式移植-寻龙主图.md`` 与
``backend/app/services/dragon_pattern.py``（只读理解，代码自行重写）。

移植的三段判定（均为 ``trade_date`` 当日命中）：

1. 寻龙线 ``EMA(EMA(C,10),10)``：当日值高于前一日视为上行（``require_ema_up``）。
   前 19 根是播种段，不给有效值。
2. 单阳：``close >= pre_close * (1 + min_gain%)``。
3. 三个形态（``pattern`` 选择，可多选 ``any``/``all``）：
   - ``wolong`` 卧龙起势：开盘低于 MA5/MA10/MA30，收盘同时站上三条均线；
   - ``n_cannon`` N形炮：当日涨停，且前一根距最近涨停 9 根内只出现 1 次涨停、
     期间日涨跌绝对值均 < 9%；
   - ``dragon_out`` 见龙出水：两连板后 5~13 根内出现地量，且 MACD 柱由弱转强
     （``M[i] > M[i-1]`` 且 ``M[i-1] < M[i-2]``）。

涨停只认 ``limit_up_pool(limit_type='up')``，不用前复权价重算（除权日会失真）。

原回测结论：三个形态 5 日胜率都不到 50%（N形炮 46.4% / 卧龙起势 47.2% /
见龙出水 39.4%），**不是买卖点**。``status='draft'``。

防未来函数：只取 ``trade_date`` 及之前的日线与涨停池；形态窗口全部向前看，
不引用之后的数据。
"""
from __future__ import annotations

import math
from typing import Any, Sequence

from signals.base import Signal, SignalResult

DIRECTION_LONG = 1
MIN_BARS = 35
LOOKBACK_BARS = 130
PATTERN_KEYS = ("wolong", "n_cannon", "dragon_out")


def _ema(values: Sequence[float], n: int) -> list[float]:
    """EMA(X,N)：首根用 X[0] 播种，之后 ``(2X + (N-1)EMA')/(N+1)``。"""
    a = 2.0 / (n + 1.0)
    out: list[float] = []
    prev = values[0] if values else 0.0
    for i, x in enumerate(values):
        prev = x if i == 0 else a * x + (1.0 - a) * prev
        out.append(prev)
    return out


def _ma(values: Sequence[float], n: int) -> list[float | None]:
    """MA(X,N)：不足 N 根给 None，不补 0。"""
    out: list[float | None] = [None] * len(values)
    total = 0.0
    for i, x in enumerate(values):
        total += x
        if i >= n:
            total -= values[i - n]
        if i >= n - 1:
            out[i] = total / n
    return out


def _extremum(values: Sequence[float], i: int, n: float, kind: str) -> float:
    """LLV / HHV 的最近 n 根（含当前根）。n<=0 退化为当前根。"""
    width = min(int(n), i + 1) if math.isfinite(n) and n > 0 else 1
    seg = values[i - width + 1 : i + 1]
    return min(seg) if kind == "min" else max(seg)


def _bars_last(flags: Sequence[bool], i: int) -> float:
    for j in range(i, -1, -1):
        if flags[j]:
            return float(i - j)
    return math.inf


def _count_true(flags: Sequence[bool], i: int, n: int) -> int:
    return sum(1 for j in range(max(0, i - n + 1), i + 1) if flags[j])


def _hits(
    bars: Sequence[Any], zt: Sequence[bool]
) -> dict[str, list[str]]:
    """单只股票逐日形态命中；``bars`` 升序，``zt`` 与 bars 等长。"""
    n = len(bars)
    empty: dict[str, list[str]] = {k: [] for k in PATTERN_KEYS}
    if n < MIN_BARS or n != len(zt):
        return empty

    dates = [b.trade_date for b in bars]
    opens = [float(b.open) for b in bars]
    closes = [float(b.close) for b in bars]
    vols = [float(b.volume or 0.0) for b in bars]
    out: dict[str, list[str]] = {k: [] for k in PATTERN_KEYS}

    # N形炮：当日涨停 + 前一日满足「蓄势 + 9 根内仅一次涨停」
    chg = [0.0] + [
        abs(closes[i] / closes[i - 1] - 1) * 100 if closes[i - 1] else 0.0
        for i in range(1, n)
    ]
    for i in range(1, n):
        if not zt[i]:
            continue
        prev = i - 1
        span = _bars_last(zt, prev)
        small = _extremum(chg, prev, span, "max") < 9
        if small and _count_true(zt, prev, 9) == 1 and span > 1:
            out["n_cannon"].append(dates[i])

    # 卧龙起势：一阳穿 MA5/MA10/MA30
    m5, m10, m30 = _ma(closes, 5), _ma(closes, 10), _ma(closes, 30)
    for i in range(n):
        if all(
            arr[i] is not None and closes[i] > arr[i] and opens[i] < arr[i]
            for arr in (m5, m10, m30)
        ):
            out["wolong"].append(dates[i])

    # 见龙出水：两连板后缩量 + MACD 柱共振
    e12, e26 = _ema(closes, 12), _ema(closes, 26)
    dif = [e12[i] - e26[i] for i in range(n)]
    dea = _ema(dif, 9)
    macd = [(dif[i] - dea[i]) * 2 for i in range(n)]
    two_zt = [zt[i] and i > 0 and zt[i - 1] for i in range(n)]
    last_two = -1
    for i in range(2, n):
        if two_zt[i]:
            last_two = i
        span = i - last_two if last_two >= 0 else math.inf
        vol_ok = span >= 1 and vols[i - 1] == _extremum(vols, i, span, "min")
        resonance = macd[i] > macd[i - 1] and macd[i - 1] < macd[i - 2]
        if 5 <= span <= 13 and vol_ok and resonance:
            out["dragon_out"].append(dates[i])
    return out


class Xunlong(Signal):
    id = "xunlong"
    name = "寻龙主图"
    version = "0.1.0"
    inputs = [
        {
            "dataset": "stock_daily",
            "fields": ["open", "high", "low", "close", "pre_close", "volume", "pct_chg"],
        },
        {"dataset": "limit_up_pool", "fields": ["code", "trade_date", "board_count"]},
    ]
    params = {
        "pattern": {
            "type": "str",
            "default": "wolong",
            "choices": ["wolong", "n_cannon", "dragon_out", "any", "all"],
        },
        "require_ema_up": {"type": "bool", "default": True},
        "require_single_yang": {"type": "bool", "default": False},
        "min_gain": {"type": "float", "default": 7.0, "min": 0.0, "max": 30.0},
        "min_bars": {"type": "int", "default": MIN_BARS, "min": 35, "max": 250},
    }
    as_of_rule = (
        "只取 trade_date 及之前的日线与涨停池；EMA/MA/MACD 与三形态窗口全部"
        "向前回看，不引用 trade_date 之后的数据。"
    )
    output = {
        "direction": "1",
        "score": "命中形态数与寻龙线上行强度归一化，截断到 0..1",
        "reason": "命中形态、寻龙线值与前值、当日涨幅、量比",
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
        start = calendar[max(0, ti - LOOKBACK_BARS + 1)]

        pattern = params["pattern"]
        wanted = (
            list(PATTERN_KEYS)
            if pattern in ("any", "all")
            else [pattern]
        )
        need_all = pattern == "all"

        window = view.bars_window(start, trade_date)
        if not window:
            return [], {"status": "no_data", "reason": "窗口内无日线"}

        pool_rows = view.limit_up_rows(start, trade_date)
        zt_dates: dict[str, set[str]] = {}
        for row in pool_rows:
            zt_dates.setdefault(row.code, set()).add(row.trade_date)

        skipped = {"insufficient_history": 0, "no_pattern": 0, "ema_down": 0, "not_single_yang": 0}
        results: list[SignalResult] = []

        for code, bars in window.items():
            if not bars or bars[-1].trade_date != trade_date:
                continue
            if len(bars) < params["min_bars"]:
                skipped["insufficient_history"] += 1
                continue
            closes = [float(b.close) for b in bars]
            ema_line = _ema(_ema(closes, 10), 10)
            today = bars[-1]
            prev_line = ema_line[-2] if len(ema_line) >= 20 else None
            if params["require_ema_up"] and (prev_line is None or not ema_line[-1] > prev_line):
                skipped["ema_down"] += 1
                continue
            if params["require_single_yang"]:
                pre = today.pre_close
                if pre is None or pre <= 0 or today.close < pre * (1 + params["min_gain"] / 100):
                    skipped["not_single_yang"] += 1
                    continue

            zt_set = zt_dates.get(code, set())
            flags = [b.trade_date in zt_set for b in bars]
            per = _hits(bars, flags)
            hit_today = [k for k in wanted if trade_date in per.get(k, [])]
            if not hit_today or (need_all and len(hit_today) < len(wanted)):
                skipped["no_pattern"] += 1
                continue

            gain = today.pct_chg
            if gain is None and today.pre_close:
                gain = (today.close / today.pre_close - 1) * 100
            vol_ratio = self._vol_ratio(bars)
            ema_strength = (
                0.0
                if prev_line is None or prev_line <= 0
                else min(1.0, (ema_line[-1] / prev_line - 1) * 100)
            )
            score = min(1.0, (len(hit_today) / 3.0) * 0.5 + ema_strength * 0.5)
            gain_txt = "—" if gain is None else f"{gain:+.2f}%"
            results.append(
                SignalResult(
                    code=code,
                    trade_date=trade_date,
                    direction=DIRECTION_LONG,
                    score=round(score, 4),
                    reason=(
                        f"命中{'/'.join(hit_today)}，寻龙线{ema_line[-1]:.3f}"
                        f"(前{prev_line:.3f})，涨跌{gain_txt}，量比{vol_ratio:.2f}"
                    ),
                )
            )

        meta: dict[str, Any] = {
            "pattern": pattern,
            "require_ema_up": params["require_ema_up"],
            "require_single_yang": params["require_single_yang"],
            "scanned": len(window),
            "skipped": skipped,
            "backtest_conclusion": (
                "原回测：三形态 5 日胜率均 <50%（N形炮46.4%/卧龙起势47.2%/见龙出水39.4%），"
                "不是买卖点"
            ),
        }
        return results, meta

    @staticmethod
    def _vol_ratio(bars: Sequence[Any]) -> float:
        """当日量 / 前 5 日均量（不含当日）；不足 5 根返回 0。"""
        if len(bars) < 6:
            return 0.0
        prev = [float(b.volume or 0.0) for b in bars[-6:-1]]
        avg = sum(prev) / len(prev)
        if avg <= 0:
            return 0.0
        return float(bars[-1].volume or 0.0) / avg


def signal() -> Xunlong:
    return Xunlong()
