"""信号组合回测：固定持有期（cohort）模型 + walkforward + 等权基准。

为什么不直接用 `BacktestEngine`：它的节奏是「每 `rebalance_every` 个交易日把
目标集合整体重排到等权」，适合轮换型信号；而「信号日建仓、持有 H 个交易日后
清仓」是一个**队列**问题——每天可能开一批新仓，同时有一批到期要卖。本模块只
复用 T6 的撮合内核（`Matcher` / `Portfolio` / `metrics` / `DataAccess` 闸门），
时序与 T6 完全一致：

    T 日 15:30 收盘 → 生成信号（as_of = T）
    T+1 09:30 开盘 → 等权买入，成交价 = T+1 开盘价 × (1 + 滑点)
    T+1+H 09:30 开盘 → 整批卖出；跌停/停牌拒单则顺延到下一个交易日

资金：每个新队列取**当日收盘净值 / H** 作为预算，队列内等权。稳态下最多 H 个
队列同时在场，合计不超过净值。队列仓位不随其他队列盈亏漂移。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from engine import metrics
from engine.calendar import TradingCalendar
from engine.data import DataAccess, DataStore
from engine.matcher import FeeModel, Fill, Matcher, Order
from engine.portfolio import Portfolio
from engine.signals import SignalSource, select_targets, validate_signal_rows
from engine.walkforward import WalkForwardConfig, _chain


@dataclass
class CohortConfig:
    holding_days: int = 5
    top_n: int = 5
    initial_cash: float = 1_000_000.0
    slippage_bps: float = 5.0
    lot: int = 100


@dataclass
class CohortResult:
    dates: list[str] = field(default_factory=list)
    equity: list[float] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    pnls: list[float] = field(default_factory=list)
    traded_notional: float = 0.0
    signal_rows: int = 0
    cohorts_opened: int = 0
    exposure: list[float] = field(default_factory=list)  # 每日总市值/净值
    params: dict = field(default_factory=dict)

    def metrics(self) -> dict:
        out = metrics.summarize(self.equity, self.pnls, self.traded_notional)
        out["cohorts"] = self.cohorts_opened
        out["signal_rows"] = self.signal_rows
        # 平均仓位：信号稀疏时年化收益天然偏低，必须与仓位一起读
        out["avg_exposure"] = (
            round(sum(self.exposure) / len(self.exposure), 6) if self.exposure else 0.0
        )
        return out

    def fingerprint(self) -> str:
        import hashlib

        h = hashlib.sha256()
        for d, e in zip(self.dates, self.equity):
            h.update(f"{d}:{e:.6f}\n".encode())
        for f in self.fills:
            h.update(
                f"{f.trade_date}:{f.code}:{f.side}:{f.qty}:{f.price:.6f}:{f.status}\n".encode()
            )
        return h.hexdigest()


@dataclass
class _Cohort:
    """一个队列：T+1 开盘买入，持有 H 个交易日后开始卖出。"""

    entry_index: int  # 实际成交日（T+1）在 dates 中的下标
    maturity_index: int  # 开始卖出的下标
    positions: dict[str, int] = field(default_factory=dict)
    filled: bool = False


class CohortBacktest:
    def __init__(
        self,
        store: DataStore,
        calendar: TradingCalendar,
        signal_source: SignalSource,
        matcher: Matcher,
        config: CohortConfig | None = None,
        st_lookup: Callable[[str, str], bool | None] | None = None,
    ):
        self.store = store
        self.calendar = calendar
        self.signal_source = signal_source
        self.matcher = matcher
        self.config = config or CohortConfig()
        self.st_lookup = st_lookup

    def _is_st(self, code: str, trade_date: str) -> bool:
        """按成交日判定 ST；无 lookup 时保持旧行为（按非 ST）。"""
        if self.st_lookup is None:
            return False
        return bool(self.st_lookup(code, trade_date))

    # ------------------------------------------------------------------ 主循环
    def run(self, start: str, end: str) -> CohortResult:
        cfg = self.config
        dates = self.calendar.between(start, end)
        res = CohortResult(
            params={
                "holding_days": cfg.holding_days,
                "top_n": cfg.top_n,
                "initial_cash": cfg.initial_cash,
                "slippage_bps": self.matcher.slippage_bps,
                "start": start,
                "end": end,
            }
        )
        pf = Portfolio(initial_cash=cfg.initial_cash)
        cohorts: list[_Cohort] = []
        pending_buys: list[tuple[_Cohort, list[Order]]] = []

        for i, d in enumerate(dates):
            access = self.store.access(d)

            # ---- 1. 开盘：先卖到期队列（含前一日拒单顺延），再买新队列
            for c in cohorts:
                if not c.filled or c.maturity_index > i or not c.positions:
                    continue
                sells = [
                    Order(
                        code,
                        "sell",
                        qty,
                        dates[i - 1] if i else d,
                        reason="cohort_exit",
                        is_st=self._is_st(code, d),
                    )
                    for code, qty in sorted(c.positions.items())
                    if qty > 0
                ]
                if not sells:
                    continue
                fills = self.matcher.execute(sells, d, access, pf)
                res.fills.extend(fills)
                for f in fills:
                    if f.status == "filled":
                        c.positions[f.code] = max(0, c.positions.get(f.code, 0) - f.qty)
                        if c.positions[f.code] == 0:
                            del c.positions[f.code]
                # 未卖出的部分保持 c.positions，下一交易日继续尝试

            for c, buys in pending_buys:
                fills = self.matcher.execute(buys, d, access, pf)
                res.fills.extend(fills)
                c.filled = True
                for f in fills:
                    if f.status == "filled" and f.side == "buy":
                        c.positions[f.code] = c.positions.get(f.code, 0) + f.qty
                if c.positions:
                    cohorts.append(c)
                    res.cohorts_opened += 1
            pending_buys = []

            # ---- 2. 收盘：盯市 + 结算（当日买入转可卖）
            for code in list(pf.positions):
                bar = self.store.bar(code, d)
                if bar is not None and bar.close is not None:
                    pf.mark(code, bar.close)
            pf.settle()
            res.dates.append(d)
            eq = pf.equity()
            res.equity.append(eq)
            res.exposure.append(pf.gross_exposure() / eq if eq > 0 else 0.0)

            # ---- 3. 收盘后生成信号 → 下一交易日开盘建仓
            rows = validate_signal_rows(self.signal_source.generate(access, d), d)
            res.signal_rows += len(rows)
            if not rows:
                continue
            targets = select_targets(rows, cfg.top_n)
            if not targets:
                continue
            if i + 1 >= len(dates):
                continue
            exec_date = dates[i + 1]
            budget = pf.equity() / max(1, cfg.holding_days)
            buys = self._build_buys(d, exec_date, targets, budget, access)
            if not buys:
                continue
            cohort = _Cohort(entry_index=i + 1, maturity_index=i + 1 + cfg.holding_days)
            pending_buys.append((cohort, buys))

        res.traded_notional = pf.traded_notional
        res.pnls = list(pf.realized_pnls)
        return res

    # ------------------------------------------------------------------ 内部
    def _build_buys(
        self, date: str, exec_date: str, targets: list[str], budget: float, access: DataAccess
    ) -> list[Order]:
        """按 date 收盘价估算整手数；实际成交价是次日开盘价（含滑点）。"""
        per_name = budget / len(targets)
        orders: list[Order] = []
        for code in targets:
            bar = access.get(code, date)
            if bar is None or bar.close is None or bar.close <= 0:
                continue
            qty = int(per_name / bar.close) // self.config.lot * self.config.lot
            if qty >= self.config.lot:
                orders.append(
                    Order(
                        code,
                        "buy",
                        qty,
                        date,
                        reason="cohort_entry",
                        is_st=self._is_st(code, exec_date),
                    )
                )
        return orders


# ---------------------------------------------------------------------------
# 等权全市场基准
# ---------------------------------------------------------------------------


def _closes_by_date(store: DataStore) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for (code, d), bar in store.bars.items():
        if bar.close is None:
            continue
        out.setdefault(d, {})[code] = bar.close
    return out


def equal_weight_returns(
    store: DataStore, dates: list[str], closes: dict[str, dict[str, float]] | None = None
) -> list[float]:
    """每日等权全市场收益：对 `dates` 内相邻两日都有收盘价的代码取
    `close_t / close_{t-1} - 1` 的算术平均。返回长度 len(dates)-1。

    与策略净值对齐：策略在 dates[0] 也是初始现金（当日无收益），
    所以基准净值同样从 dates[0] 的 1.0 起算。
    """
    closes = closes if closes is not None else _closes_by_date(store)
    out: list[float] = []
    for prev_date, d in zip(dates, dates[1:]):
        cur = closes.get(d, {})
        prev = closes.get(prev_date, {})
        rets = [cur[c] / prev[c] - 1.0 for c in cur if c in prev and prev[c] > 0]
        out.append(sum(rets) / len(rets) if rets else 0.0)
    return out


def benchmark_equity(
    store: DataStore, dates: list[str], closes: dict[str, dict[str, float]] | None = None
) -> list[float]:
    """等权基准净值（起点 1.0，长度 = len(dates)）。"""
    if not dates:
        return []
    eq = [1.0]
    for r in equal_weight_returns(store, dates, closes):
        eq.append(eq[-1] * (1.0 + r))
    return eq


# ---------------------------------------------------------------------------
# walkforward（窗口切分与 engine.walkforward 一致：train 250 / test 60 / step 60）
# ---------------------------------------------------------------------------


@dataclass
class CohortWindow:
    test_start: str
    test_end: str
    test_metrics: dict
    test_equity: list[float]
    test_dates: list[str]
    test_pnls: list[float]
    test_notional: float
    benchmark_equity: list[float]


@dataclass
class CohortWalkForward:
    windows: list[CohortWindow] = field(default_factory=list)
    oos_dates: list[str] = field(default_factory=list)
    oos_equity: list[float] = field(default_factory=list)
    oos_benchmark: list[float] = field(default_factory=list)
    config: dict = field(default_factory=dict)

    def metrics(self) -> dict:
        pnls = [p for w in self.windows for p in w.test_pnls]
        out = metrics.summarize(self.oos_equity, pnls, 0.0)
        turns = [metrics.turnover(w.test_notional, w.test_equity) for w in self.windows]
        out["turnover"] = round(sum(turns) / len(turns), 6) if turns else 0.0
        out["cohorts"] = sum(w.test_metrics.get("cohorts", 0) for w in self.windows)
        out["signal_rows"] = sum(w.test_metrics.get("signal_rows", 0) for w in self.windows)
        exposures = [w.test_metrics.get("avg_exposure", 0.0) for w in self.windows]
        out["avg_exposure"] = round(sum(exposures) / len(exposures), 6) if exposures else 0.0
        return out

    def benchmark_metrics(self) -> dict:
        return metrics.summarize(self.oos_benchmark, [], 0.0)

    def excess(self) -> dict:
        a, b = self.metrics(), self.benchmark_metrics()
        return {
            "annual_return": round(a["annual_return"] - b["annual_return"], 6),
            "total_return": round(a["total_return"] - b["total_return"], 6),
            "sharpe": round(a["sharpe"] - b["sharpe"], 6),
            "max_drawdown": round(a["max_drawdown"] - b["max_drawdown"], 6),
        }

    def fingerprint(self) -> str:
        import hashlib

        h = hashlib.sha256()
        for w in self.windows:
            h.update(f"{w.test_start}:{w.test_end}\n".encode())
            for d, e in zip(w.test_dates, w.test_equity):
                h.update(f"{d}:{e:.6f}\n".encode())
        for d, e in zip(self.oos_dates, self.oos_benchmark):
            h.update(f"bench:{d}:{e:.6f}\n".encode())
        return h.hexdigest()


def run_walkforward_cohorts(
    store: DataStore,
    calendar: TradingCalendar,
    make_source,
    *,
    start: str | None = None,
    end: str | None = None,
    config: CohortConfig | None = None,
    wf_config: WalkForwardConfig | None = None,
    slippage_bps: float = 5.0,
    closes: dict[str, dict[str, float]] | None = None,
    st_lookup: Callable[[str, str], bool | None] | None = None,
) -> CohortWalkForward:
    """按 engine.walkforward 的窗口切分跑队列回测。

    与 `engine.walkforward` 的唯一差异：本任务每个配置只有一组固定参数，
    train 段不参与选参，因此只跑 test 段。窗口位置与长度完全一致
    （train 250 / test 60 / step 60），OOS 为若干段首尾相接的 60 日。
    """
    wf = wf_config or WalkForwardConfig()
    cfg = config or CohortConfig()
    dates = calendar.between(start, end)
    needed = wf.train + wf.test
    if len(dates) < needed:
        raise ValueError(f"可用交易日 {len(dates)} < train+test={needed}，无法切窗口")
    closes = closes if closes is not None else _closes_by_date(store)

    out = CohortWalkForward(
        config={
            "train": wf.train,
            "test": wf.test,
            "step": wf.step,
            "holding_days": cfg.holding_days,
            "top_n": cfg.top_n,
            "slippage_bps": slippage_bps,
            "start": start,
            "end": end,
        }
    )
    cursor = 0
    while cursor + needed <= len(dates):
        test_dates = dates[cursor + wf.train : cursor + needed]
        o_start, o_end = test_dates[0], test_dates[-1]
        res = CohortBacktest(
            store,
            calendar,
            make_source({}),
            Matcher(fees=FeeModel(), slippage_bps=slippage_bps),
            cfg,
            st_lookup=st_lookup,
        ).run(o_start, o_end)
        bench = benchmark_equity(store, res.dates, closes)
        out.windows.append(
            CohortWindow(
                test_start=o_start,
                test_end=o_end,
                test_metrics=res.metrics(),
                test_equity=res.equity,
                test_dates=res.dates,
                test_pnls=list(res.pnls),
                test_notional=res.traded_notional,
                benchmark_equity=bench,
            )
        )
        out.oos_dates.extend(res.dates)
        out.oos_equity.extend(res.equity)
        out.oos_benchmark.extend(bench)
        cursor += wf.step

    out.oos_equity = _chain(out.oos_equity, wf.test, cfg.initial_cash)
    out.oos_benchmark = _chain_benchmark(out.oos_benchmark, wf.test)
    return out


def _chain_benchmark(equity: list[float], test_len: int) -> list[float]:
    """基准净值逐窗口归一到 1 后拼接，与策略净值同口径。"""
    out: list[float] = []
    base = 1.0
    i = 0
    while i < len(equity):
        seg = equity[i : i + test_len]
        if not seg or seg[0] <= 0:
            break
        first = seg[0]
        for v in seg:
            out.append(base * (v / first))
        base = out[-1]
        i += test_len
    return out
