"""Cohort 撮合按成交日 ST 判板幅（5%/10%）的端到端测试。"""

from __future__ import annotations

from engine import report
from engine.calendar import TradingCalendar
from engine.cohort import CohortBacktest, CohortConfig, run_walkforward_cohorts
from engine.data import DataStore
from engine.matcher import FeeModel, Matcher
from engine.signals import SignalRow, StaticSignalSource
from engine.walkforward import WalkForwardConfig
from signals.auxdata import Aux
from tests.engine.conftest import make_bar


def _store(code: str, dates: list[str], opens: dict[str, float] | None = None) -> DataStore:
    opens = opens or {}
    rows = []
    for d in dates:
        rows.append(make_bar(code, d, opens.get(d, 10.0), 10.0, 10.0))
    return DataStore.from_rows(rows)


def _run(
    store: DataStore,
    dates: list[str],
    signals: dict[str, list[SignalRow]],
    st_lookup=None,
    holding_days: int = 1,
) -> list:
    cal = TradingCalendar.from_dates(store.dates)
    res = CohortBacktest(
        store,
        cal,
        StaticSignalSource(signals),
        Matcher(fees=FeeModel(), slippage_bps=0.0),
        CohortConfig(holding_days=holding_days, top_n=1),
        st_lookup=st_lookup,
    ).run(dates[0], dates[-1])
    return res.fills


def _buys(fills: list) -> list:
    return [f for f in fills if f.side == "buy"]


def _sells(fills: list) -> list:
    return [f for f in fills if f.side == "sell"]


def _always_st(code: str, trade_date: str) -> bool:
    return True


def test_sz_st_buy_rejected_before_reform_and_filled_after():
    code = "000001.SZ"
    pre = ["2026-07-01", "2026-07-02", "2026-07-03"]
    post = ["2026-07-03", "2026-07-06", "2026-07-07"]
    before = _buys(
        _run(
            _store(code, pre, {"2026-07-03": 10.50}),
            pre,
            {"2026-07-02": [SignalRow(code, "2026-07-02", 1, 1.0)]},
            _always_st,
        )
    )
    assert len(before) == 1
    assert before[0].status == "rejected"
    assert before[0].reason == "涨停不可买"

    after = _buys(
        _run(
            _store(code, post, {"2026-07-06": 10.50}),
            post,
            {"2026-07-03": [SignalRow(code, "2026-07-03", 1, 1.0)]},
            _always_st,
        )
    )
    assert len(after) == 1
    assert after[0].status == "filled"
    assert after[0].trade_date == "2026-07-06"


def test_sh_st_buy_5pct_fills_after_reform():
    # 沪市主板 ST 与深市同断点：断点后 10% 才涨停，10.50 可成交
    code = "600000.SH"
    dates = ["2026-07-03", "2026-07-06", "2026-07-07"]
    buys = _buys(
        _run(
            _store(code, dates, {"2026-07-06": 10.50}),
            dates,
            {"2026-07-03": [SignalRow(code, "2026-07-03", 1, 1.0)]},
            lambda c, d: True,
        )
    )
    assert len(buys) == 1
    assert buys[0].status == "filled"


def test_sh_st_buy_rejected_at_10pct_after_reform():
    code = "600000.SH"
    dates = ["2026-07-03", "2026-07-06", "2026-07-07"]
    buys = _buys(
        _run(
            _store(code, dates, {"2026-07-06": 11.00}),
            dates,
            {"2026-07-03": [SignalRow(code, "2026-07-03", 1, 1.0)]},
            lambda c, d: True,
        )
    )
    assert len(buys) == 1
    assert buys[0].status == "rejected"
    assert buys[0].reason == "涨停不可买"


def test_no_lookup_and_non_st_lookup_match_old_fills():
    code = "000001.SZ"
    dates = [
        "2026-07-01",
        "2026-07-02",
        "2026-07-03",
        "2026-07-06",
        "2026-07-07",
        "2026-07-08",
    ]
    signals = {d: [SignalRow(code, d, 1, 1.0)] for d in dates[:-1]}
    store = _store(
        code,
        dates,
        {
            "2026-07-03": 10.50,
            "2026-07-06": 9.50,
            "2026-07-07": 10.20,
            "2026-07-08": 10.00,
        },
    )

    old = _run(store, dates, signals)
    non_st = _run(store, dates, signals, lambda c, d: False)
    unknown = _run(store, dates, signals, lambda c, d: None)

    def key(fills):
        return [
            (f.side, f.code, f.qty, f.price, f.trade_date, f.signal_date, f.status, f.reason)
            for f in fills
        ]

    assert key(old) == key(non_st) == key(unknown)
    assert [f.status for f in old] == ["filled"] * len(old)
    assert len(old) >= 2


def test_sell_rejected_before_reform_and_filled_after():
    code = "000001.SZ"

    pre = ["2026-07-01", "2026-07-02", "2026-07-03"]
    pre_fills = _run(
        _store(code, pre, {"2026-07-03": 9.50}),
        pre,
        {"2026-07-01": [SignalRow(code, "2026-07-01", 1, 1.0)]},
        _always_st,
    )
    sells = _sells(pre_fills)
    assert len(sells) == 1
    assert sells[0].status == "rejected"
    assert sells[0].reason == "跌停不可卖"

    post = ["2026-07-02", "2026-07-03", "2026-07-06"]
    post_fills = _run(
        _store(code, post, {"2026-07-06": 9.50}),
        post,
        {"2026-07-02": [SignalRow(code, "2026-07-02", 1, 1.0)]},
        _always_st,
    )
    sells = _sells(post_fills)
    assert len(sells) == 1
    assert sells[0].status == "filled"
    assert sells[0].trade_date == "2026-07-06"


def test_buy_uses_execution_date_st_not_signal_date():
    code = "000001.SZ"
    dates = ["2026-07-01", "2026-07-02", "2026-07-03"]
    signals = {"2026-07-02": [SignalRow(code, "2026-07-02", 1, 1.0)]}
    store = _store(code, dates, {"2026-07-03": 10.50})

    # 信号日 ST、成交日摘帽：按成交日（非 ST，10% 板幅）应成交。
    cleared = _buys(
        _run(
            store,
            dates,
            signals,
            lambda c, d: {"2026-07-02": True, "2026-07-03": False}.get(d, False),
        )
    )
    assert len(cleared) == 1
    assert cleared[0].status == "filled"

    # 信号日非 ST、成交日被 ST：按成交日（ST，5% 板幅）应拒单。
    flagged = _buys(
        _run(
            store,
            dates,
            signals,
            lambda c, d: {"2026-07-02": False, "2026-07-03": True}.get(d, False),
        )
    )
    assert len(flagged) == 1
    assert flagged[0].status == "rejected"
    assert flagged[0].reason == "涨停不可买"


def test_sell_uses_execution_date_st_not_signal_date():
    code = "000001.SZ"
    dates = ["2026-07-01", "2026-07-02", "2026-07-03"]
    signals = {"2026-07-01": [SignalRow(code, "2026-07-01", 1, 1.0)]}
    store = _store(code, dates, {"2026-07-03": 9.50})

    # 卖出信号日 ST、成交日摘帽：按成交日（非 ST，10% 板幅）应成交。
    cleared = _sells(
        _run(
            store,
            dates,
            signals,
            lambda c, d: {"2026-07-02": True, "2026-07-03": False}.get(d, False),
        )
    )
    assert len(cleared) == 1
    assert cleared[0].status == "filled"

    # 卖出信号日非 ST、成交日被 ST：按成交日（ST，5% 板幅）应拒单。
    flagged = _sells(
        _run(
            store,
            dates,
            signals,
            lambda c, d: {"2026-07-02": False, "2026-07-03": True}.get(d, False),
        )
    )
    assert len(flagged) == 1
    assert flagged[0].status == "rejected"
    assert flagged[0].reason == "跌停不可卖"


def test_walkforward_passes_lookup_to_each_window():
    dates = [f"2024-{1 + i // 28:02d}-{1 + i % 28:02d}" for i in range(90)]
    dates = sorted(set(dates))
    code = "600000.SH"
    rows = []
    for i, d in enumerate(dates):
        price = 10.0 + i * 0.01
        rows.append(make_bar(code, d, price, price, price - 0.01))
    store = DataStore.from_rows(rows)
    cal = TradingCalendar.from_dates(store.dates)
    table = {d: [SignalRow(code, d, 1, 1.0)] for d in dates}

    calls: list[tuple[str, str]] = []

    def lookup(c: str, d: str):
        calls.append((c, d))
        return False

    wf = run_walkforward_cohorts(
        store,
        cal,
        lambda _p: StaticSignalSource(table),
        config=CohortConfig(holding_days=2, top_n=1),
        wf_config=WalkForwardConfig(train=30, test=10, step=10),
        st_lookup=lookup,
    )

    assert wf.windows
    assert calls
    assert all(c == code for c, _ in calls)
    for _, d in calls:
        assert any(w.test_start <= d <= w.test_end for w in wf.windows)
    touched = {
        i for i, w in enumerate(wf.windows) for _, d in calls if w.test_start <= d <= w.test_end
    }
    assert touched == set(range(len(wf.windows)))


def test_report_omits_lookup_without_st_source():
    assert report._st_lookup(Aux()) is None
    aux = Aux(st_codes={"000001"}, st_source="stock_meta")
    lookup = report._st_lookup(aux)
    assert lookup is not None
    assert lookup("000001.SZ", "2026-07-03") is True
    assert lookup("600000.SH", "2026-07-03") is False


def test_report_lookup_uses_trade_date():
    aux = Aux(
        st_by_date={"2026-07-03": {"000001"}, "2026-07-06": set()},
        st_covered_dates={"2026-07-03", "2026-07-06"},
        st_source="stock_daily.is_st",
    )
    lookup = report._st_lookup(aux)
    assert lookup("000001.SZ", "2026-07-03") is True
    assert lookup("000001.SZ", "2026-07-06") is False
