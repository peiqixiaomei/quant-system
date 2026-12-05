"""BacktestEngine 按成交日 ST 判板幅：三处 rebalance Order 的 is_st 口径。"""

from __future__ import annotations

import pytest

from engine.backtest import BacktestConfig, BacktestEngine
from engine.calendar import TradingCalendar
from engine.data import DataStore
from engine.matcher import FeeModel, Matcher
from engine.signals import SignalRow, StaticSignalSource
from tests.engine.conftest import DATES, make_bar


def _store(code: str, dates: list[str], opens: dict[str, float]) -> DataStore:
    rows = [make_bar(code, d, opens.get(d, 10.0), 10.0, 10.0) for d in dates]
    return DataStore.from_rows(rows)


def _run(
    code: str,
    dates: list[str],
    opens: dict[str, float],
    signals: dict[str, list[SignalRow]],
    st_lookup=None,
) -> list:
    store = _store(code, dates, opens)
    cal = TradingCalendar.from_dates(store.dates)
    return BacktestEngine(
        store,
        cal,
        StaticSignalSource(signals),
        Matcher(fees=FeeModel(), slippage_bps=0.0),
        BacktestConfig(rebalance_every=1, top_n=1),
        st_lookup=st_lookup,
    ).run(dates[0], dates[-1]).fills


def _always_st(code: str, trade_date: str) -> bool:
    return True


def _buys(fills: list) -> list:
    return [f for f in fills if f.side == "buy"]


def _sells(fills: list) -> list:
    return [f for f in fills if f.side == "sell"]


# ------------------------------------------------------------------ 深市主板 ST 买入
@pytest.mark.parametrize("exec_date", ["2026-07-03"])
def test_sz_st_buy_rejected_at_5pct_before_reform(exec_date):
    code = "000001.SZ"
    dates = ["2026-07-02", exec_date]
    fills = _run(
        code,
        dates,
        {exec_date: 10.50},
        {"2026-07-02": [SignalRow(code, "2026-07-02", 1, 1.0)]},
        _always_st,
    )
    buys = _buys(fills)
    assert len(buys) == 1
    assert buys[0].trade_date == exec_date
    assert buys[0].status == "rejected"
    assert buys[0].reason == "涨停不可买"


@pytest.mark.parametrize("exec_date", ["2026-07-06", "2026-07-07"])
def test_sz_st_buy_5pct_fills_on_and_after_reform(exec_date):
    code = "000001.SZ"
    dates = ["2026-07-03", exec_date]
    fills = _run(
        code,
        dates,
        {exec_date: 10.50},
        {"2026-07-03": [SignalRow(code, "2026-07-03", 1, 1.0)]},
        _always_st,
    )
    buys = _buys(fills)
    assert len(buys) == 1
    assert buys[0].trade_date == exec_date
    assert buys[0].status == "filled"
    assert buys[0].price == pytest.approx(10.50)


@pytest.mark.parametrize("exec_date", ["2026-07-06", "2026-07-07"])
def test_sz_st_buy_rejected_at_10pct_on_and_after_reform(exec_date):
    code = "000001.SZ"
    dates = ["2026-07-03", exec_date]
    fills = _run(
        code,
        dates,
        {exec_date: 11.00},
        {"2026-07-03": [SignalRow(code, "2026-07-03", 1, 1.0)]},
        _always_st,
    )
    buys = _buys(fills)
    assert len(buys) == 1
    assert buys[0].status == "rejected"
    assert buys[0].reason == "涨停不可买"


# ------------------------------------------------------------------ 深市主板 ST 卖出
def test_sz_st_sell_rejected_at_5pct_before_reform():
    code = "000001.SZ"
    dates = ["2026-07-01", "2026-07-02", "2026-07-03"]
    signals = {
        "2026-07-01": [SignalRow(code, "2026-07-01", 1, 1.0)],
        "2026-07-02": [SignalRow(code, "2026-07-02", 0, 0.0)],
    }
    fills = _run(code, dates, {"2026-07-02": 10.20, "2026-07-03": 9.50}, signals, _always_st)
    buys = _buys(fills)
    sells = _sells(fills)
    assert len(buys) == 1 and buys[0].status == "filled"
    assert len(sells) == 1
    assert sells[0].trade_date == "2026-07-03"
    assert sells[0].status == "rejected"
    assert sells[0].reason == "跌停不可卖"


def test_sz_st_sell_5pct_fills_after_reform():
    code = "000001.SZ"
    dates = ["2026-07-02", "2026-07-03", "2026-07-06"]
    signals = {
        "2026-07-02": [SignalRow(code, "2026-07-02", 1, 1.0)],
        "2026-07-03": [SignalRow(code, "2026-07-03", 0, 0.0)],
    }
    fills = _run(code, dates, {"2026-07-03": 10.20, "2026-07-06": 9.50}, signals, _always_st)
    buys = _buys(fills)
    sells = _sells(fills)
    assert len(buys) == 1 and buys[0].status == "filled"
    assert len(sells) == 1
    assert sells[0].trade_date == "2026-07-06"
    assert sells[0].status == "filled"
    assert sells[0].price == pytest.approx(9.50)


def test_rebalance_trim_sell_carries_execution_date_st():
    """rebalance_trim 路径同样按成交日 ST 判跌停：同日同价的非 ST 卖出应成交。"""
    rows = []
    for i, d in enumerate(DATES):
        for code, base in (("600000.SH", 10.0), ("000001.SZ", 20.0)):
            prev = base + i * 0.1
            cur = base + (i + 1) * 0.1
            open_ = 9.60 if (code == "600000.SH" and d == DATES[2]) else cur
            rows.append(make_bar(code, d, open_=open_, close=cur, pre_close=prev))
    store = DataStore.from_rows(rows)
    cal = TradingCalendar.from_dates(store.dates)
    table = {
        DATES[0]: [SignalRow("600000.SH", DATES[0], 1, 0.9)],
        DATES[1]: [
            SignalRow("600000.SH", DATES[1], 1, 0.9),
            SignalRow("000001.SZ", DATES[1], 1, 0.8),
        ],
        DATES[2]: [SignalRow("000001.SZ", DATES[2], 1, 0.8)],
        DATES[4]: [SignalRow("600000.SH", DATES[4], 1, 0.9)],
    }
    cfg = BacktestConfig(rebalance_every=1, top_n=2)

    def run(st_lookup):
        return BacktestEngine(
            store,
            cal,
            StaticSignalSource(table),
            Matcher(fees=FeeModel(), slippage_bps=0.0),
            cfg,
            st_lookup=st_lookup,
        ).run(DATES[0], DATES[-1]).fills

    def trim_of(fills):
        return [
            f
            for f in fills
            if f.code == "600000.SH"
            and f.side == "sell"
            and f.trade_date == DATES[2]
            and f.signal_date == DATES[1]
        ]

    st_trim = trim_of(run(_always_st))
    plain_trim = trim_of(run(None))
    assert len(st_trim) == 1 and len(plain_trim) == 1
    assert st_trim[0].status == "rejected"
    assert st_trim[0].reason == "跌停不可卖"
    assert plain_trim[0].status == "filled"
    assert plain_trim[0].price == pytest.approx(9.60)


# ------------------------------------------------------------------ 沪市主板 ST 同断点
def test_sh_st_buy_5pct_fills_after_reform():
    # 沪市主板 ST 与深市同断点：断点后 10% 才涨停，10.50 可成交
    code = "600000.SH"
    dates = ["2026-07-03", "2026-07-06"]
    fills = _run(
        code,
        dates,
        {"2026-07-06": 10.50},
        {"2026-07-03": [SignalRow(code, "2026-07-03", 1, 1.0)]},
        _always_st,
    )
    buys = _buys(fills)
    assert len(buys) == 1
    assert buys[0].status == "filled"


def test_sh_st_buy_rejected_at_10pct_after_reform():
    code = "600000.SH"
    dates = ["2026-07-03", "2026-07-06"]
    fills = _run(
        code,
        dates,
        {"2026-07-06": 11.00},
        {"2026-07-03": [SignalRow(code, "2026-07-03", 1, 1.0)]},
        _always_st,
    )
    buys = _buys(fills)
    assert len(buys) == 1
    assert buys[0].status == "rejected"
    assert buys[0].reason == "涨停不可买"


# ------------------------------------------------------------------ 退化路径 / 日期口径
def test_no_lookup_does_not_reject_same_order():
    code = "000001.SZ"
    dates = ["2026-07-02", "2026-07-03"]
    fills = _run(
        code,
        dates,
        {"2026-07-03": 10.50},
        {"2026-07-02": [SignalRow(code, "2026-07-02", 1, 1.0)]},
        None,
    )
    buys = _buys(fills)
    assert len(buys) == 1
    assert buys[0].status == "filled"
    assert buys[0].price == pytest.approx(10.50)


def test_lookup_uses_execution_date_not_signal_date():
    code = "000001.SZ"
    dates = ["2026-07-02", "2026-07-03"]
    calls: list[tuple[str, str]] = []

    def lookup(c: str, d: str) -> bool:
        calls.append((c, d))
        return False

    _run(
        code,
        dates,
        {"2026-07-03": 10.50},
        {"2026-07-02": [SignalRow(code, "2026-07-02", 1, 1.0)]},
        lookup,
    )
    assert calls == [(code, "2026-07-03")]


# ------------------------------------------------------------------ 退化路径逐笔 fill 回归
# 期望值在改动前的 origin/master（ebc521c）上跑出后硬编码。
_BASELINE_FILLS = [
    ("2024-01-03", "600000.SH", "buy", 98000, 10.2),
    ("2024-01-04", "600000.SH", "sell", 49000, 10.3),
    ("2024-01-04", "000001.SZ", "buy", 24700, 20.3),
    ("2024-01-05", "600000.SH", "sell", 49000, 10.4),
    ("2024-01-05", "000001.SZ", "buy", 24900, 20.4),
    ("2024-01-09", "000001.SZ", "sell", 49600, 20.6),
    ("2024-01-09", "600000.SH", "buy", 96500, 10.6),
]


def test_none_lookup_fills_match_pre_change_baseline():
    rows = []
    for i, d in enumerate(DATES):
        for code, base in (("600000.SH", 10.0), ("000001.SZ", 20.0)):
            prev = base + i * 0.1
            cur = base + (i + 1) * 0.1
            rows.append(make_bar(code, d, open_=cur, close=cur, pre_close=prev))
    store = DataStore.from_rows(rows)
    cal = TradingCalendar.from_dates(store.dates)
    table = {
        DATES[0]: [SignalRow("600000.SH", DATES[0], 1, 0.9)],
        DATES[1]: [
            SignalRow("600000.SH", DATES[1], 1, 0.9),
            SignalRow("000001.SZ", DATES[1], 1, 0.8),
        ],
        DATES[2]: [SignalRow("000001.SZ", DATES[2], 1, 0.8)],
        DATES[4]: [SignalRow("600000.SH", DATES[4], 1, 0.9)],
    }
    res = BacktestEngine(
        store,
        cal,
        StaticSignalSource(table),
        Matcher(fees=FeeModel(), slippage_bps=0.0),
        BacktestConfig(rebalance_every=1, top_n=2),
    ).run(DATES[0], DATES[-1])

    got = [(f.trade_date, f.code, f.side, f.qty, f.price) for f in res.fills]
    assert got == _BASELINE_FILLS
    assert all(f.status == "filled" for f in res.fills)
    assert {f.reason for f in res.fills} == {
        "rebalance_in",
        "rebalance_out",
        "rebalance_trim",
    }
