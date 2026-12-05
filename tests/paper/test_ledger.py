"""账本内核：建账户 → 下单 → 撮合 → 持仓 → 卖出 → 现金/P·L（全部手算）。"""
from __future__ import annotations

import pytest

from paper.ledger import LedgerError
from paper.verify import verify_account

CODE = "600000.SH"


def test_buy_fill_position_and_cash(ledger, broker, store):
    acc = ledger.create_account("测试账户", 100_000.0)
    # T 日收盘后下单，T+1（01-03 开盘 10.30）成交
    oid = ledger.submit_order(acc, CODE, "buy", 1000, 10.20, "2024-01-02")
    assert ledger.order(oid)["status"] == "pending"

    res = broker.settle(acc, "2024-01-03", store.access("2024-01-03"))
    assert len(res.filled) == 1
    fill = res.filled[0]
    assert fill.price == pytest.approx(10.30)          # 开盘价，非 01-02 收盘 10.20
    assert fill.qty == 1000
    assert fill.fee_total == pytest.approx(5.10)       # 佣金 5 + 过户 0.10

    # 现金 = 100000 - 10300 - 5.10
    assert ledger.cash(acc) == pytest.approx(89_694.90)
    pos = ledger.positions(acc)
    assert len(pos) == 1 and pos[0]["qty"] == 1000
    assert pos[0]["avg_cost"] == pytest.approx(10.3051, abs=1e-4)
    assert ledger.order(oid)["status"] == "filled"
    assert ledger.order(oid)["order_date"] == "2024-01-02"
    assert ledger.order(oid)["fill_date"] == "2024-01-03"


def test_sell_returns_cash_and_fifo_pnl(ledger, broker, store):
    acc = ledger.create_account("测试账户", 100_000.0)
    ledger.submit_order(acc, CODE, "buy", 1000, 10.20, "2024-01-02")
    broker.settle(acc, "2024-01-03", store.access("2024-01-03"))

    # 01-04 收盘后下卖单，01-05 开盘 10.20 成交
    ledger.submit_order(acc, CODE, "sell", 1000, 10.40, "2024-01-04")
    res = broker.settle(acc, "2024-01-05", store.access("2024-01-05"))
    assert len(res.filled) == 1
    assert res.filled[0].price == pytest.approx(10.20)
    # 卖出费用：佣金 5 + 印花 10.20 + 过户 0.10 = 15.30
    assert res.filled[0].fee_total == pytest.approx(15.30)

    assert ledger.positions(acc) == []
    assert ledger.cash(acc) == pytest.approx(99_879.60)   # 89694.90 + 10200 - 15.30

    # FIFO 已实现盈亏 = 10200 - 15.30 - 10305.10
    pnl = ledger.pnl(acc, "2024-01-05", {})
    assert pnl["realized_pnl"] == pytest.approx(-120.40)
    assert pnl["market_value"] == 0.0
    assert pnl["total_assets"] == pytest.approx(99_879.60)
    assert pnl["total_pnl"] == pytest.approx(-120.40)


def test_pnl_marks_positions_at_close(ledger, broker, store):
    acc = ledger.create_account("测试账户", 100_000.0)
    ledger.submit_order(acc, CODE, "buy", 1000, 10.20, "2024-01-02")
    broker.settle(acc, "2024-01-03", store.access("2024-01-03"))

    # 01-03 收盘 10.50 估值：浮盈 = (10.50 - 10.3051) * 1000
    pnl = ledger.pnl(acc, "2024-01-03", {CODE: 10.50})
    assert pnl["market_value"] == pytest.approx(10_500.00)
    assert pnl["unrealized_pnl"] == pytest.approx(194.90, abs=0.01)
    assert pnl["total_assets"] == pytest.approx(89_694.90 + 10_500.00)
    assert pnl["total_pnl"] == pytest.approx(194.90, abs=0.01)


def test_verify_passes_with_initial_cash(ledger, broker, store):
    acc = ledger.create_account("测试账户", 100_000.0)
    ledger.submit_order(acc, CODE, "buy", 1000, 10.20, "2024-01-02")
    broker.settle(acc, "2024-01-03", store.access("2024-01-03"))
    ledger.submit_order(acc, CODE, "sell", 1000, 10.40, "2024-01-04")
    broker.settle(acc, "2024-01-05", store.access("2024-01-05"))

    rep = verify_account(ledger, acc, "2024-01-05", {}, initial_cash=100_000.0)
    assert rep.ok, rep.render()
    assert all(c.ok for c in rep.checks)


def test_verify_detects_broken_position(ledger, broker, store, conn):
    acc = ledger.create_account("测试账户", 100_000.0)
    ledger.submit_order(acc, CODE, "buy", 1000, 10.20, "2024-01-02")
    broker.settle(acc, "2024-01-03", store.access("2024-01-03"))
    conn.execute("UPDATE paper_position SET qty=900 WHERE account_id=?", (acc,))
    conn.commit()

    rep = verify_account(ledger, acc, "2024-01-03", {CODE: 10.50})
    assert not rep.ok
    names = {c.name for c in rep.checks if not c.ok}
    assert "持仓 = 成交净额" in names


def test_submit_order_validation(ledger):
    acc = ledger.create_account("测试账户", 10_000.0)
    with pytest.raises(LedgerError):
        ledger.submit_order("nope", CODE, "buy", 100, 10.0, "2024-01-02")
    with pytest.raises(LedgerError):
        ledger.submit_order(acc, CODE, "hold", 100, 10.0, "2024-01-02")
    with pytest.raises(LedgerError):
        ledger.submit_order(acc, CODE, "buy", 0, 10.0, "2024-01-02")
