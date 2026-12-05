"""撮合复用：涨跌停/停牌拒单、T+1、资金不足、防未来函数。"""
from __future__ import annotations

import pytest

from engine.data import DataStore
from tests.paper.conftest import make_bar

CODE = "600000.SH"


def _store(*bars) -> DataStore:
    return DataStore.from_rows(list(bars))


def test_limit_up_buy_rejected(ledger, broker):
    # pre_close=10，涨停价 11；01-03 开盘即涨停
    store = _store(
        make_bar(CODE, "2024-01-02", 10.0, 10.0, 9.9),
        make_bar(CODE, "2024-01-03", 11.0, 11.0, 10.0),
    )
    acc = ledger.create_account("涨停", 100_000.0)
    ledger.submit_order(acc, CODE, "buy", 100, 10.0, "2024-01-02")
    res = broker.settle(acc, "2024-01-03", store.access("2024-01-03"))
    assert res.filled == []
    assert res.rejected[0]["reason"] == "涨停不可买"
    assert ledger.positions(acc) == []
    assert ledger.orders(acc)[0]["status"] == "rejected"


def test_limit_down_sell_rejected(ledger, broker):
    # 先 01-03 买入，01-04 开盘跌停卖出被拒
    store = _store(
        make_bar(CODE, "2024-01-02", 10.0, 10.0, 9.9),
        make_bar(CODE, "2024-01-03", 10.0, 10.0, 10.0),
        make_bar(CODE, "2024-01-04", 9.0, 9.0, 10.0),
    )
    acc = ledger.create_account("跌停", 100_000.0)
    ledger.submit_order(acc, CODE, "buy", 1000, 10.0, "2024-01-02")
    broker.settle(acc, "2024-01-03", store.access("2024-01-03"))
    assert ledger.positions(acc)[0]["qty"] == 1000

    ledger.submit_order(acc, CODE, "sell", 1000, 10.0, "2024-01-03")
    res = broker.settle(acc, "2024-01-04", store.access("2024-01-04"))
    assert res.filled == []
    assert res.rejected[0]["reason"] == "跌停不可卖"
    assert ledger.positions(acc)[0]["qty"] == 1000


def test_suspended_stock_rejected(ledger, broker):
    # 01-04 无行情 = 停牌
    store = _store(
        make_bar(CODE, "2024-01-02", 10.0, 10.0, 9.9),
        make_bar(CODE, "2024-01-03", 10.0, 10.0, 10.0),
    )
    acc = ledger.create_account("停牌", 100_000.0)
    ledger.submit_order(acc, CODE, "buy", 100, 10.0, "2024-01-02")
    res = broker.settle(acc, "2024-01-04", store.access("2024-01-04"))
    assert res.filled == []
    assert res.rejected[0]["reason"] == "停牌或无行情"


def test_t1_same_day_buy_cannot_sell(ledger, broker):
    store = _store(
        make_bar(CODE, "2024-01-02", 10.0, 10.0, 9.9),
        make_bar(CODE, "2024-01-03", 10.0, 10.0, 10.0),
    )
    acc = ledger.create_account("T+1", 100_000.0)
    ledger.submit_order(acc, CODE, "buy", 1000, 10.0, "2024-01-02")
    # 当日（01-03）下的卖单不会在 01-03 撮合（pending_orders 要求委托日 < 执行日）
    sell_id = ledger.submit_order(acc, CODE, "sell", 1000, 10.0, "2024-01-03")
    res = broker.settle(acc, "2024-01-03", store.access("2024-01-03"))
    assert [f.side for f in res.filled] == ["buy"]
    assert ledger.order(sell_id)["status"] == "pending"

    # 即使把卖单委托日伪造成 01-02 同日撮合，也会因 available=0 被拒
    forced = ledger.submit_order(acc, CODE, "sell", 1000, 10.0, "2024-01-02")
    res2 = broker.settle(acc, "2024-01-03", store.access("2024-01-03"))
    assert ledger.order(forced)["status"] == "rejected"
    assert "无可卖持仓" in res2.rejected[-1]["reason"]


def test_insufficient_cash_rejected(ledger, broker):
    store = _store(
        make_bar(CODE, "2024-01-02", 10.0, 10.0, 9.9),
        make_bar(CODE, "2024-01-03", 10.0, 10.0, 10.0),
    )
    acc = ledger.create_account("穷账户", 1_000.0)
    ledger.submit_order(acc, CODE, "buy", 1000, 10.0, "2024-01-02")
    res = broker.settle(acc, "2024-01-03", store.access("2024-01-03"))
    assert res.filled == []
    assert res.rejected[0]["reason"] == "现金不足"
    assert ledger.cash(acc) == pytest.approx(1_000.0)


def test_fill_uses_next_open_not_close(ledger, broker):
    """防未来函数：T 日收盘后下单，成交价必须是 T+1 开盘，不能是 T 日或 T+1 收盘。"""
    store = _store(
        make_bar(CODE, "2024-01-02", 10.00, 10.20, 9.90),
        make_bar(CODE, "2024-01-03", 10.30, 10.50, 10.20),   # T：收盘 10.50
        make_bar(CODE, "2024-01-04", 10.60, 10.40, 10.50),   # T+1：开盘 10.60
    )
    acc = ledger.create_account("防前视", 100_000.0)
    ledger.submit_order(acc, CODE, "buy", 100, 10.50, "2024-01-03")

    # 开盘视图不暴露收盘价，从源头杜绝用收盘撮合
    bar = store.access("2024-01-04").get_open(CODE, "2024-01-04")
    assert bar.close is None and bar.high is None and bar.low is None

    res = broker.settle(acc, "2024-01-04", store.access("2024-01-04"))
    assert res.filled[0].price == pytest.approx(10.60)
    assert res.filled[0].price != pytest.approx(10.50)   # T 日收盘
    assert res.filled[0].price != pytest.approx(10.40)   # T+1 收盘


def test_settle_rejects_future_access(ledger, broker, store):
    from paper.ledger import LedgerError
    acc = ledger.create_account("越界", 100_000.0)
    with pytest.raises(LedgerError):
        broker.settle(acc, "2024-01-03", store.access("2024-01-08"))
