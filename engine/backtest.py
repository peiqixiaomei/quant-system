"""单窗口回测主循环。

时序（每个交易日 d）：
1. 开盘：执行上一交易日收盘生成的订单（matcher，T+1）。
2. 收盘：按 d 收盘价盯市，记录净值；生成 d 日信号，计算 d+1 开盘要下的单。
3. 日终：Portfolio.settle()，当日买入转为可卖。

信号在 d 收盘后生成，`access.as_of = d`，只能看到 d 及以前的数据。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from engine import metrics
from engine.calendar import TradingCalendar
from engine.data import DataAccess, DataStore
from engine.matcher import Fill, Matcher, Order
from engine.portfolio import Portfolio
from engine.signals import (SignalSource, StaticSignalSource, select_targets,
                            validate_signal_rows)


@dataclass
class BacktestConfig:
    initial_cash: float = 1_000_000.0
    top_n: int = 5
    rebalance_every: int = 20        # 每隔多少个交易日换一次目标
    slippage_bps: float = 5.0


@dataclass
class BacktestResult:
    dates: list[str] = field(default_factory=list)
    equity: list[float] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    pnls: list[float] = field(default_factory=list)
    traded_notional: float = 0.0
    signal_rows: int = 0
    params: dict = field(default_factory=dict)

    def metrics(self) -> dict:
        return metrics.summarize(self.equity, self.pnls, self.traded_notional)

    def fingerprint(self) -> str:
        """可复现性指纹：对日期+净值做 sha256（6 位小数），不依赖浮点格式差异。"""
        import hashlib
        h = hashlib.sha256()
        for d, e in zip(self.dates, self.equity):
            h.update(f"{d}:{e:.6f}\n".encode())
        for f in self.fills:
            h.update(f"{f.trade_date}:{f.code}:{f.side}:{f.qty}:{f.price:.6f}\n".encode())
        return h.hexdigest()


class BacktestEngine:
    def __init__(self, store: DataStore, calendar: TradingCalendar,
                 signal_source: SignalSource, matcher: Matcher,
                 config: BacktestConfig | None = None,
                 st_lookup: Callable[[str, str], bool | None] | None = None):
        self.store = store
        self.calendar = calendar
        self.signal_source = signal_source
        self.matcher = matcher
        self.config = config or BacktestConfig()
        self.st_lookup = st_lookup

    def _is_st(self, code: str, trade_date: str) -> bool:
        """按成交日判定 ST；无 lookup 时保持旧行为（按非 ST）。"""
        if self.st_lookup is None:
            return False
        return bool(self.st_lookup(code, trade_date))

    def run(self, start: str, end: str) -> BacktestResult:
        cfg = self.config
        dates = self.calendar.between(start, end)
        result = BacktestResult(params={
            "initial_cash": cfg.initial_cash, "top_n": cfg.top_n,
            "rebalance_every": cfg.rebalance_every,
            "slippage_bps": self.matcher.slippage_bps,
            "start": start, "end": end,
        })
        portfolio = Portfolio(initial_cash=cfg.initial_cash)
        pending: list[Order] = []
        last_signal_day: str | None = None
        last_targets: list[str] = []

        for i, d in enumerate(dates):
            # ---- 1. 开盘撮合（订单来自上一交易日收盘信号）
            if pending:
                access = self.store.access(d)   # as_of = d，开盘价是 d 日已知
                fills = self.matcher.execute(pending, d, access, portfolio)
                result.fills.extend(fills)
                pending = []

            # ---- 2. 收盘盯市
            for code in list(portfolio.positions):
                bar = self.store.bar(code, d)          # 收盘后：完整 Bar
                if bar is not None and bar.close is not None:
                    portfolio.mark(code, bar.close)
            portfolio.settle()
            result.dates.append(d)
            result.equity.append(portfolio.equity())

            # ---- 3. 收盘后生成信号（只能看 <= d）
            access = self.store.access(d)
            if self._should_signal(d, last_signal_day):
                raw = self.signal_source.generate(access, d)
                rows = validate_signal_rows(raw, d)
                result.signal_rows += len(rows)
                last_signal_day = d
                if not rows:
                    continue          # 当日无信号 ≠ 清仓；保持现有持仓
                targets = select_targets(rows, cfg.top_n)
                # 目标集合不变则不重排，避免无意义的手续费与滑点。
                # 静态信号表、以及任何「同一批目标会连续返回多日」的包装源都
                # 依赖这条：只在成员变化时下单，否则每日按漂移后的价格重算
                # 整手数会持续产生微调交易（滑点与费用被凭空放大）。
                if targets != last_targets:
                    exec_date = dates[i + 1] if i + 1 < len(dates) else None
                    pending = self._build_orders(d, exec_date, targets, portfolio, access)
                    last_targets = targets

        result.traded_notional = portfolio.traded_notional
        result.pnls = list(portfolio.realized_pnls)
        return result

    def _should_signal(self, date: str, last_signal_day: str | None) -> bool:
        """轮换节奏。

        显式信号源（CSV/静态表）逐日问一次，由信号自身决定哪天有单；
        内置轮换信号按 `rebalance_every` 交易日触发。
        """
        if last_signal_day is None:
            return True
        if isinstance(self.signal_source, StaticSignalSource):
            return True
        # sessions() 含两端：sessions(d0, d0) == 1。持有 k 个交易日应满足
        # 「距上次信号已过 k 个交易日」，即 sessions - 1 >= k，故用 > k。
        return self.calendar.sessions(last_signal_day, date) > self.config.rebalance_every

    def _build_orders(self, date: str, exec_date: str | None, targets: list[str],
                      portfolio: Portfolio, access: DataAccess) -> list[Order]:
        orders: list[Order] = []
        target_set = set(targets)
        def is_st(code: str) -> bool:
            return self._is_st(code, exec_date) if exec_date else False

        # 卖出不在目标里的持仓（可卖部分）
        for code in list(portfolio.positions):
            if code in target_set:
                continue
            avail = portfolio.available(code)
            if avail > 0:
                orders.append(Order(code, "sell", avail, date,
                                    reason="rebalance_out", is_st=is_st(code)))
        if not targets:
            return orders
        # 等权目标金额：用当日收盘价估算，实际以次日开盘价成交
        equity = portfolio.equity()
        weight = 1.0 / len(targets)
        for code in targets:
            bar = access.get(code, date)
            if bar is None or bar.close is None or bar.close <= 0:
                continue
            have = portfolio.qty(code)
            target_qty = int(equity * weight / bar.close) // 100 * 100
            delta = target_qty - have
            if delta >= 100:
                orders.append(Order(code, "buy", delta, date,
                                    reason="rebalance_in", is_st=is_st(code)))
            elif delta <= -100 and portfolio.available(code) > 0:
                qty = min(-delta, portfolio.available(code))
                orders.append(Order(code, "sell", qty, date,
                                    reason="rebalance_trim", is_st=is_st(code)))
        return orders


def run_once(store: DataStore, calendar: TradingCalendar, signal_source: SignalSource,
             matcher: Matcher, start: str, end: str,
             config: BacktestConfig | None = None) -> BacktestResult:
    return BacktestEngine(store, calendar, signal_source, matcher, config).run(start, end)
