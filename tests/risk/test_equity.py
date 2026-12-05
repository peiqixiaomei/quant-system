"""estimate_high_water：窗口不含执行日当日收盘（防未来函数）+ 与闸门串联。"""
from __future__ import annotations

import sqlite3

import pytest

from engine.data import DataStore
from engine.matcher import FeeModel, Matcher
from paper.broker import Broker
from paper.ledger import Ledger
from paper.store import SCHEMA
from risk.equity import estimate_high_water
from risk.rules import RiskConfig, check_order
from tests.paper.conftest import make_bar

CODE = "600000.SH"


@pytest.fixture()
def ledger() -> Ledger:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    yield Ledger(conn)
    conn.close()


def _store(*bars) -> DataStore:
    return DataStore.from_rows(list(bars))


def test_estimate_high_water_excludes_exec_date_close(ledger):
    """执行日当天暴涨：high_water 只反映此前收盘，不受当日收盘影响。"""
    store = _store(
        make_bar(CODE, "2024-01-02", 10.0, 10.0, 9.9),
        make_bar(CODE, "2024-01-03", 10.0, 10.0, 10.0),
        # 执行日当天收盘暴涨到 100
        make_bar(CODE, "2024-01-04", 10.0, 100.0, 10.0),
    )
    acc = ledger.create_account("未来函数", 100_000.0)
    oid = ledger.submit_order(acc, CODE, "buy", 1000, 10.0, "2024-01-02")
    ledger.fill_order(oid, 10.0, "2024-01-03", fees=0.0)
    # 现金 90000 + 1000 股，01-02/01-03 收盘均 10 → 高点 100000
    hw = estimate_high_water(ledger, acc, "2024-01-04", store.access("2024-01-04"))
    assert hw == pytest.approx(100_000.0)
    # 若误含当日收盘 100，则会是 190000
    assert hw != pytest.approx(190_000.0)


def test_estimate_high_water_none_without_dates_or_closes(ledger):
    """无历史日期（窗口空）→ None；回撤 check applicable=False。"""
    store = _store(make_bar(CODE, "2024-01-04", 10.0, 10.0, 9.9))
    acc = ledger.create_account("无历史", 100_000.0)
    hw = estimate_high_water(ledger, acc, "2024-01-04", store.access("2024-01-04"))
    assert hw is None

    from engine.portfolio import Portfolio
    pf = Portfolio(initial_cash=100_000.0, cash=100_000.0)
    decision = check_order(
        {"code": CODE, "side": "buy", "qty": 100, "price": 10.0},
        pf, RiskConfig(enabled=True), high_water=hw,
    )
    drawdown = next(c for c in decision.checks if c["rule_id"] == "max_drawdown_halt")
    assert drawdown["applicable"] is False


def test_settle_uses_estimated_high_water_to_halt(ledger, tmp_path, monkeypatch):
    """不显式传 high_water：按估算值触发回撤熔断，拒绝新开仓。"""
    monkeypatch.setenv("QUANT_RISK_CONFIG", str(tmp_path / "none.json"))
    # 历史收盘 30 → 估算高点 = 现金 90000 + 1000×30 = 120000；
    # 闸门当前权益 = 90000 + 1000×10（avg_cost）= 100000 → 回撤 16.67% > 15%。
    store = _store(
        make_bar(CODE, "2024-01-02", 10.0, 30.0, 10.0),
        make_bar(CODE, "2024-01-03", 10.0, 30.0, 10.0),
        make_bar("000001.SZ", "2024-01-04", 10.0, 10.0, 10.0),
    )
    acc = ledger.create_account("估算熔断", 100_000.0)
    oid = ledger.submit_order(acc, CODE, "buy", 1000, 10.0, "2024-01-02")
    ledger.fill_order(oid, 10.0, "2024-01-03", fees=0.0)
    opening = ledger.submit_order(acc, "000001.SZ", "buy", 100, 10.0, "2024-01-03")

    # 先确认估算路径给出的高点（不含执行日收盘）能触发熔断。
    hw = estimate_high_water(ledger, acc, "2024-01-04", store.access("2024-01-04"))
    assert hw == pytest.approx(120_000.0)

    broker = Broker(ledger, Matcher(fees=FeeModel(), slippage_bps=0.0),
                    risk_config=RiskConfig(enabled=True))
    res = broker.settle(acc, "2024-01-04", store.access("2024-01-04"))

    assert [r["order_id"] for r in res.risk_rejected] == [opening]
    assert res.risk_rejected[0]["rule_id"] == "max_drawdown_halt"
    assert "0.1667" in res.risk_rejected[0]["reason"]
    assert ledger.order(opening)["status"] == "rejected"
