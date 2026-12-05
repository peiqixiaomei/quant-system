"""龙头首阴（longtou_shouyin）。

口径来源：``D:/codefile/Codex/ai-hub/docs/v8-龙头首阴-20261128.md``（只抄口径，不抄代码）。

判定：
1. 连板序列**只认涨停池** ``limit_up_pool(limit_type='up')``，不用日线复算涨停。
   连板 = 涨停池行按交易日历连续排列的一段；``board_count`` 由池给出。
2. 断板后 ``max_wait`` 个交易日内，第一根「``close < open`` 且当日收跌」的日 K
   即首阴。收跌判据优先用 ``pct_chg < 0``，缺失时退回 ``close < pre_close``。
3. 若第一根阴线是跌停（``is_limit_down=1``）且未开 ``include_limit_down``：
   **不跳过它**去找后面的阴线——直接判该轮无首阴。
4. 首阴日期需落在 ``trade_date`` 前 ``lookback`` 个交易日内。
5. 龙头口径 ``scope``：
   - ``sector``：断板前最后涨停日的 ``board_count`` ≥ 同行业当日最高连板；
   - ``market``：≥ 全市场当日最高连板；
   - ``all``：不筛。
6. ``exclude_st``：剔除 ST。无 ST 数据源时无法剔除，meta 标 ``st_source=none``。

防未来函数：所有取数经 ``view``（``trade_date <= as_of`` 硬约束），
涨停池、日线、行业映射均不含 ``trade_date`` 之后的信息。
"""
from __future__ import annotations

from typing import Any

from signals.base import Bar, RunResult, Signal, SignalResult

DIRECTION_LONG = 1


def _is_bearish(bar: Bar) -> bool:
    if bar.open is None or bar.close is None:
        return False
    if not bar.close < bar.open:
        return False
    if bar.pct_chg is not None:
        return bar.pct_chg < 0
    return bar.pre_close is not None and bar.close < bar.pre_close


class LongtouShouyin(Signal):
    id = "longtou_shouyin"
    name = "龙头首阴"
    version = "0.1.0"
    inputs = [
        {"dataset": "limit_up_pool", "fields": ["code", "trade_date", "board_count"]},
        {"dataset": "stock_daily", "fields": ["open", "close", "pre_close", "pct_chg", "is_limit_down"]},
    ]
    params = {
        "lookback": {"type": "int", "default": 10, "min": 3, "max": 60},
        "min_streak": {"type": "int", "default": 3, "min": 2, "max": 20},
        "max_wait": {"type": "int", "default": 5, "min": 1, "max": 15},
        "scope": {"type": "str", "default": "sector", "choices": ["sector", "market", "all"]},
        "include_limit_down": {"type": "bool", "default": False},
        "exclude_st": {"type": "bool", "default": True},
    }
    as_of_rule = (
        "仅使用 trade_date 及之前的涨停池与日线；首阴判定只用断板后已收盘的日 K，"
        "不引用 trade_date 之后的数据。"
    )
    output = {
        "direction": "1",
        "score": "断板前连板数 / 全市场当日最高连板，截断到 0..1",
        "reason": "连板高度、断板日、首阴日、当日涨跌幅",
    }
    sample_gate = 1
    status = "draft"

    def evaluate(
        self, view: Any, trade_date: str, params: dict[str, Any]
    ) -> tuple[list[SignalResult], dict[str, Any]]:
        lookback = params["lookback"]
        min_streak = params["min_streak"]
        max_wait = params["max_wait"]
        scope = params["scope"]
        include_limit_down = params["include_limit_down"]
        exclude_st = params["exclude_st"]

        calendar = view.calendar()
        if not calendar or calendar[-1] != trade_date:
            return [], {"status": "no_data", "reason": f"{trade_date} 无日线数据"}

        idx = {d: i for i, d in enumerate(calendar)}
        ti = idx[trade_date]
        window_start_idx = max(0, ti - lookback + 1)
        window_start = calendar[window_start_idx]
        # 连板序列需要断板前的历史，向后再多取 min_streak+max_wait 个交易日。
        pool_start_idx = max(0, window_start_idx - (min_streak + max_wait + 2))
        pool_start = calendar[pool_start_idx]

        pool_rows = view.limit_up_rows(pool_start, trade_date)
        if not pool_rows:
            return [], {
                "status": "no_data",
                "reason": "涨停池在窗口内无 limit_type='up' 数据",
                "st_source": view.aux.source_for(trade_date),
                "st_snapshot_source": view.aux.st_snapshot_source,
                "industry_source": view.aux.industry_source,
            }

        # code -> {date: board_count}
        streaks: dict[str, dict[str, int]] = {}
        for row in pool_rows:
            if row.board_count is None:
                continue
            streaks.setdefault(row.code, {})[row.trade_date] = row.board_count

        # 全市场每日最高连板
        market_max: dict[str, int] = {}
        for m in streaks.values():
            for d, bc in m.items():
                if bc > market_max.get(d, 0):
                    market_max[d] = bc

        # 行业每日最高连板（仅 scope=sector 且行业可用时）
        sector_max: dict[tuple[str, str], int] = {}
        if scope == "sector" and view.aux.has_industry:
            for code, m in streaks.items():
                sec = view.industry_of(code)
                if sec is None:
                    continue
                for d, bc in m.items():
                    key = (sec, d)
                    if bc > sector_max.get(key, 0):
                        sector_max[key] = bc

        effective_scope = scope
        degraded = False
        if scope == "sector" and not view.aux.has_industry:
            effective_scope = "market"
            degraded = True

        results: list[SignalResult] = []
        skipped = {
            "no_daily": 0,
            "not_leader": 0,
            "st": 0,
            "limit_down_first_yin": 0,
            "no_first_yin": 0,
            "out_of_lookback": 0,
        }

        for code, m in streaks.items():
            dates = sorted(m)
            for run in _consecutive_runs(dates, idx):
                last = run[-1]
                board = m[last]
                if board < min_streak:
                    continue
                last_i = idx[last]

                # 龙头身份
                if effective_scope == "market":
                    if board < market_max.get(last, board):
                        skipped["not_leader"] += 1
                        continue
                elif effective_scope == "sector":
                    sec = view.industry_of(code)
                    if sec is None or board < sector_max.get((sec, last), board):
                        skipped["not_leader"] += 1
                        continue

                # 断板后找首阴
                first_yin: Bar | None = None
                first_yin_is_limit_down = False
                for k in range(1, max_wait + 1):
                    j = last_i + k
                    if j >= len(calendar):
                        break
                    d = calendar[j]
                    bars = view.bars(code, end=d, limit=1)
                    if not bars or bars[-1].trade_date != d:
                        continue  # 停牌/无日线：不当 0，继续等
                    bar = bars[-1]
                    if _is_bearish(bar):
                        first_yin = bar
                        first_yin_is_limit_down = bool(bar.is_limit_down)
                        break
                if first_yin is None:
                    skipped["no_first_yin"] += 1
                    continue
                if first_yin_is_limit_down and not include_limit_down:
                    # 不跳过跌停首阴去找后面的阴线
                    skipped["limit_down_first_yin"] += 1
                    continue

                if idx[first_yin.trade_date] < window_start_idx:
                    skipped["out_of_lookback"] += 1
                    continue

                if exclude_st and view.is_st(code, first_yin.trade_date):
                    skipped["st"] += 1
                    continue

                pct = first_yin.pct_chg
                pct_txt = "—" if pct is None else f"{pct:+.2f}%"
                reason = (
                    f"断板前{board}连板(断板日{last})，首阴{first_yin.trade_date}，"
                    f"开{first_yin.open:.2f}/收{first_yin.close:.2f}，涨跌{pct_txt}"
                )
                if first_yin_is_limit_down:
                    reason += "，跌停首阴(已计入)"
                base = market_max.get(last, board) or board
                score = min(1.0, board / base) if base else 0.0
                results.append(
                    SignalResult(
                        code=code,
                        trade_date=first_yin.trade_date,
                        direction=DIRECTION_LONG,
                        score=round(score, 4),
                        reason=reason,
                    )
                )

        meta: dict[str, Any] = {
            "scope": effective_scope,
            "scope_requested": scope,
            "degraded": degraded,
            "lookback": lookback,
            "min_streak": min_streak,
            "max_wait": max_wait,
            "include_limit_down": include_limit_down,
            "exclude_st": exclude_st,
            "st_source": view.aux.source_for(trade_date),
            "st_snapshot_source": view.aux.st_snapshot_source,
            "industry_source": view.aux.industry_source,
            "pool_codes": len(streaks),
            "skipped": skipped,
        }
        if view.aux.st_source == "none":
            meta["warning"] = "无 ST 数据源，exclude_st 实际未生效"
        if degraded:
            meta["warning_scope"] = "无行业映射，scope=sector 降级为 market"
        return results, meta


def _consecutive_runs(dates: list[str], idx: dict[str, int]) -> list[list[str]]:
    """按交易日历把日期切成连续段。"""
    runs: list[list[str]] = []
    if not dates:
        return runs
    cur = [dates[0]]
    for d in dates[1:]:
        if idx.get(d, -99) - idx.get(cur[-1], -999) == 1:
            cur.append(d)
        else:
            runs.append(cur)
            cur = [d]
    runs.append(cur)
    return runs


def signal() -> LongtouShouyin:
    return LongtouShouyin()
