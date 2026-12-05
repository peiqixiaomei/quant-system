"""滚动窗口回测（walkforward）。

默认窗口：train 250 / test 60 / step 60（交易日）。
- 每个窗口在 train 段按 `select_metric`（默认夏普）挑参数，再在 test 段用固定参数回测。
- test 段首尾相接不重叠；样本外净值按收益率拼接，避免资金重复计算。
- 参数网格为空时视为固定参数（只有一个候选）。

信号工厂协议：`make_source(params: dict) -> SignalSource`。工厂在每窗口重新调用，
确保参数隔离。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from engine import metrics
from engine.backtest import BacktestConfig, BacktestEngine
from engine.calendar import TradingCalendar
from engine.data import DataStore
from engine.matcher import FeeModel, Matcher
from engine.signals import SignalSource


@dataclass
class WalkForwardConfig:
    train: int = 250
    test: int = 60
    step: int = 60
    initial_cash: float = 1_000_000.0
    select_metric: str = "sharpe"


@dataclass
class WindowResult:
    train_start: str
    train_end: str
    test_start: str
    test_end: str
    best_params: dict
    train_metrics: dict
    test_metrics: dict
    test_equity: list[float] = field(default_factory=list)
    test_pnls: list[float] = field(default_factory=list)
    test_notional: float = 0.0


@dataclass
class WalkForwardResult:
    windows: list[WindowResult] = field(default_factory=list)
    oos_equity: list[float] = field(default_factory=list)
    oos_dates: list[str] = field(default_factory=list)

    def metrics(self) -> dict:
        """样本外指标。

        `oos_equity` 已按窗口归一拼接（起点=1），所以换手必须逐窗口用各自
        净值算再取均值，否则会与归一化净值量纲错配。
        """
        pnls = [p for w in self.windows for p in w.test_pnls]
        out = metrics.summarize(self.oos_equity, pnls, 0.0)
        turns = [metrics.turnover(w.test_notional, w.test_equity) for w in self.windows]
        out["turnover"] = round(sum(turns) / len(turns), 6) if turns else 0.0
        return out

    def fingerprint(self) -> str:
        import hashlib
        h = hashlib.sha256()
        for w in self.windows:
            h.update(f"{w.test_start}:{w.test_end}:{sorted(w.best_params.items())}\n".encode())
        for d, e in zip(self.oos_dates, self.oos_equity):
            h.update(f"{d}:{e:.6f}\n".encode())
        return h.hexdigest()


def _make_matcher(slippage_bps: float) -> Matcher:
    return Matcher(fees=FeeModel(), slippage_bps=slippage_bps)


def run_walkforward(
    store: DataStore,
    calendar: TradingCalendar,
    make_source: Callable[[dict], SignalSource],
    param_grid: list[dict],
    *,
    start: str | None = None,
    end: str | None = None,
    bt_config: BacktestConfig | None = None,
    wf_config: WalkForwardConfig | None = None,
    slippage_bps: float = 5.0,
) -> WalkForwardResult:
    wf = wf_config or WalkForwardConfig()
    bt = bt_config or BacktestConfig()
    grid = param_grid or [{}]
    dates = calendar.between(start, end)
    needed = wf.train + wf.test
    if len(dates) < needed:
        raise ValueError(f"可用交易日 {len(dates)} < train+test={needed}，无法切窗口")

    out = WalkForwardResult()
    cursor = 0
    while cursor + needed <= len(dates):
        train_dates = dates[cursor:cursor + wf.train]
        test_dates = dates[cursor + wf.train:cursor + needed]
        t_start, t_end = train_dates[0], train_dates[-1]
        o_start, o_end = test_dates[0], test_dates[-1]

        # ---- train：网格选参
        best_params, best_metrics = grid[0], None
        best_score = None
        for params in grid:
            source = make_source(params)
            res = BacktestEngine(store, calendar, source,
                                 _make_matcher(slippage_bps), bt).run(t_start, t_end)
            m = res.metrics()
            score = m.get(wf.select_metric, 0.0)
            if best_score is None or score > best_score:
                best_score, best_params, best_metrics = score, params, m

        # ---- test：固定参数，样本外
        source = make_source(best_params)
        test_res = BacktestEngine(store, calendar, source,
                                  _make_matcher(slippage_bps), bt).run(o_start, o_end)
        out.windows.append(WindowResult(
            train_start=t_start, train_end=t_end,
            test_start=o_start, test_end=o_end,
            best_params=dict(best_params),
            train_metrics=best_metrics or {},
            test_metrics=test_res.metrics(),
            test_equity=test_res.equity,
            test_pnls=list(test_res.pnls),
            test_notional=test_res.traded_notional,
        ))
        out.oos_dates.extend(test_res.dates)
        out.oos_equity.extend(test_res.equity)
        cursor += wf.step

    out.oos_equity = _chain(out.oos_equity, wf.test, bt.initial_cash)
    return out


def _chain(equity: list[float], test_len: int, base_capital: float) -> list[float]:
    """把各窗口独立净值（起点=初始资金）按收益率拼成一条连续净值。

    每段用 `v / base_capital` 归一，保留 test 首日收益；窗口按 step 前进、
    test 长度固定，相邻 test 段不重叠，因此不引入额外收益。
    """
    if not equity or base_capital <= 0:
        return []
    chained: list[float] = []
    base = 1.0
    i = 0
    while i < len(equity):
        seg = equity[i:i + test_len]
        if not seg:
            break
        for v in seg:
            chained.append(base * (v / base_capital))
        base = chained[-1]
        i += test_len
    return chained
