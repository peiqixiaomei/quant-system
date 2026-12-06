"""绩效指标。全部纯函数，输入为日度净值序列与成交记录，便于手算对照。

口径：
- 年化收益：几何年化，按 252 交易日/年。
- 夏普：日收益均值/标准差 * sqrt(252)，无风险利率默认 0。
- 最大回撤：净值序列的最大峰谷回撤（正数）。
- 胜率：已实现盈亏为正的卖出笔数 / 总卖出笔数。
- 盈亏比：平均盈利 / 平均亏损绝对值。
- 换手：双边成交额合计（买入 + 卖出）/ 平均净值（期间总换手，未年化）。
  注意：``traded_notional`` 累加的是买卖两边的成交额，不是单边；若要与
  「单边换手率」口径对照，需除以 2。报告里显式标注 ``turnover_side``。
"""
from __future__ import annotations

import math

TRADING_DAYS = 252


def daily_returns(equity: list[float]) -> list[float]:
    out = []
    for prev, cur in zip(equity, equity[1:]):
        out.append(cur / prev - 1.0 if prev > 0 else 0.0)
    return out


def annualized_return(equity: list[float], periods_per_year: int = TRADING_DAYS) -> float:
    """几何年化：用交易日数折算，避免依赖自然日。"""
    if len(equity) < 2 or equity[0] <= 0:
        return 0.0
    n = len(equity) - 1
    total = equity[-1] / equity[0]
    if total <= 0:
        return -1.0
    return total ** (periods_per_year / n) - 1.0


def sharpe(equity: list[float], rf: float = 0.0,
           periods_per_year: int = TRADING_DAYS) -> float:
    rets = daily_returns(equity)
    if len(rets) < 2:
        return 0.0
    excess = [r - rf / periods_per_year for r in rets]
    mean = sum(excess) / len(excess)
    var = sum((r - mean) ** 2 for r in excess) / (len(excess) - 1)
    sd = math.sqrt(var)
    if sd < 1e-12:          # 浮点噪声：恒定收益视为无波动
        return 0.0
    return mean / sd * math.sqrt(periods_per_year)


def max_drawdown(equity: list[float]) -> float:
    peak = -math.inf
    mdd = 0.0
    for v in equity:
        peak = max(peak, v)
        if peak > 0:
            mdd = max(mdd, 1.0 - v / peak)
    return mdd


def win_rate(pnls: list[float]) -> float:
    if not pnls:
        return 0.0
    return sum(1 for p in pnls if p > 0) / len(pnls)


def profit_loss_ratio(pnls: list[float]) -> float:
    wins = [p for p in pnls if p > 0]
    losses = [-p for p in pnls if p < 0]
    if not wins or not losses:
        return 0.0
    return (sum(wins) / len(wins)) / (sum(losses) / len(losses))


TURNOVER_SIDE = "two-sided"


def turnover(traded_notional: float, equity: list[float]) -> float:
    """双边（买 + 卖）成交额 / 平均净值。

    ``traded_notional`` 由 ``Portfolio`` 同时累加买卖成交额，因此结果是
    **双边**换手；除以 2 才是单边口径。这里不改数值，只把口径显式写清。
    """
    if not equity:
        return 0.0
    avg = sum(equity) / len(equity)
    return traded_notional / avg if avg > 0 else 0.0


def summarize(equity: list[float], pnls: list[float], traded_notional: float) -> dict:
    return {
        "total_return": (
            round(equity[-1] / equity[0] - 1.0, 6)
            if len(equity) >= 2 and equity[0] > 0 else 0.0
        ),
        "annual_return": round(annualized_return(equity), 6),
        "sharpe": round(sharpe(equity), 6),
        "max_drawdown": round(max_drawdown(equity), 6),
        "win_rate": round(win_rate(pnls), 6),
        "profit_loss_ratio": round(profit_loss_ratio(pnls), 6),
        "turnover": round(turnover(traded_notional, equity), 6),
        "turnover_side": TURNOVER_SIDE,
        "n_periods": len(equity),
        "n_trades": len(pnls),
    }
