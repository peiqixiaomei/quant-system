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
    assert pnl["positions"][0]["cost_basis"] == pytest.approx(10_305.10)


def test_pnl_replays_as_of_and_excludes_later_fills(ledger):
    """1 月买入、2 月卖出：查 1 月估值日时持仓仍在，现金不含 2 月卖出。"""
    acc = ledger.create_account("跨估值日", 100_000.0)
    buy = ledger.submit_order(acc, CODE, "buy", 1000, 10.0, "2024-01-02")
    ledger.fill_order(buy, 10.0, "2024-01-03")
    sell = ledger.submit_order(acc, CODE, "sell", 1000, 20.0, "2024-02-01")
    ledger.fill_order(sell, 20.0, "2024-02-02")

    jan = ledger.pnl(acc, "2024-01-05", {CODE: 15.0})
    # 买 1000@10 费用 5.10 → 现金 100000 - 10000 - 5.10
    assert jan["cash"] == pytest.approx(89_994.90)
    assert jan["market_value"] == pytest.approx(15_000.00)
    assert jan["realized_pnl"] == 0
    assert jan["unrealized_pnl"] == pytest.approx(4_994.90, abs=0.01)
    assert len(jan["positions"]) == 1 and jan["positions"][0]["qty"] == 1000

    # 2 月卖出后才计入：现金 = 89994.90 + (20000 - 卖出费用)
    feb = ledger.pnl(acc, "2024-02-05", {})
    sell_fee = ledger._fee_amount("sell", 1000, 20.0, None)
    assert feb["cash"] == pytest.approx(89_994.90 + 20_000 - sell_fee)
    assert feb["market_value"] == 0
    assert feb["positions"] == []
    assert feb["realized_pnl"] == pytest.approx(20_000 - sell_fee - 10_005.10, abs=0.01)
    assert feb["cash"] == pytest.approx(ledger.cash(acc))


def test_pnl_multi_lot_uses_fifo_cost(ledger):
    """多批次：100@10、100@20 后卖 100@15，已实现与浮盈都按 FIFO。"""
    acc = ledger.create_account("FIFO", 100_000.0)
    b1 = ledger.submit_order(acc, CODE, "buy", 100, 10.0, "2024-01-02")
    ledger.fill_order(b1, 10.0, "2024-01-03")
    b2 = ledger.submit_order(acc, CODE, "buy", 100, 20.0, "2024-01-04")
    ledger.fill_order(b2, 20.0, "2024-01-05")
    s1 = ledger.submit_order(acc, CODE, "sell", 100, 15.0, "2024-01-08")
    ledger.fill_order(s1, 15.0, "2024-01-09")

    pnl = ledger.pnl(acc, "2024-01-10", {CODE: 15.0})
    # 卖出 100 股来自 10 元那批（FIFO），剩余 100 股成本 20.05/股
    assert pnl["realized_pnl"] == pytest.approx(488.48, abs=0.01)
    assert pnl["unrealized_pnl"] == pytest.approx(-505.02, abs=0.01)
    assert pnl["realized_pnl"] == pytest.approx(ledger.fifo_realized(acc), abs=0.01)
    assert pnl["positions"][0]["avg_cost"] == pytest.approx(20.0502, abs=1e-4)
    assert pnl["positions"][0]["cost_basis"] == pytest.approx(2_005.02, abs=0.01)
    assert pnl["positions"][0]["unrealized_pnl"] == pytest.approx(-505.02, abs=0.01)
    diff = pnl["total_assets"] - pnl["initial_cash"]
    assert pnl["realized_pnl"] + pnl["unrealized_pnl"] == pytest.approx(diff, abs=0.01)


def test_pnl_as_of_latest_fill_matches_ledger_state(ledger, broker, store):
    """估值日 = 最新成交日时，/pnl 的现金与持仓与账本当前状态一致。"""
    acc = ledger.create_account("一致性", 100_000.0)
    ledger.submit_order(acc, CODE, "buy", 1000, 10.20, "2024-01-02")
    broker.settle(acc, "2024-01-03", store.access("2024-01-03"))
    ledger.submit_order(acc, CODE, "sell", 400, 10.40, "2024-01-04")
    broker.settle(acc, "2024-01-05", store.access("2024-01-05"))

    pnl = ledger.pnl(acc, "2024-01-05", {CODE: 10.30})
    assert pnl["cash"] == pytest.approx(ledger.cash(acc))
    current = {p["code"]: p["qty"] for p in ledger.positions(acc)}
    replay = {p["code"]: p["qty"] for p in pnl["positions"]}
    assert replay == current
    assert pnl["realized_pnl"] == pytest.approx(ledger.fifo_realized(acc))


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
