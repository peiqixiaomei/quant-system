"""Broker.settle 接入风控闸门：影子模式零行为变化、打开后拒单/熔断/止损标记。"""
from __future__ import annotations

import pytest

from engine.data import DataStore
from engine.matcher import FeeModel, Matcher
from paper.broker import Broker
from risk.rules import RiskConfig
from tests.paper.conftest import make_bar

CODE = "600000.SH"
OTHER = "000001.SZ"


def _store(*bars) -> DataStore:
    return DataStore.from_rows(list(bars))


@pytest.fixture()
def no_config_file(tmp_path, monkeypatch):
    """QUANT_RISK_CONFIG 指向不存在的文件 → 默认关闭（影子模式）。"""
    path = tmp_path / "risk_config.json"
    monkeypatch.setenv("QUANT_RISK_CONFIG", str(path))
    return path


def _broker(ledger, risk_config=None) -> Broker:
    return Broker(ledger, Matcher(fees=FeeModel(), slippage_bps=0.0),
                  risk_config=risk_config)


def test_default_disabled_shadow_keeps_behavior(ledger, no_config_file):
    store = _store(
        make_bar(CODE, "2024-01-02", 10.0, 10.0, 9.9),
        make_bar(CODE, "2024-01-03", 10.0, 10.0, 10.0),
    )
    acc = ledger.create_account("影子", 100_000.0)
    # 50% 单票买单，超 20% 阈值
    ledger.submit_order(acc, CODE, "buy", 5000, 10.0, "2024-01-02")

    res = _broker(ledger).settle(acc, "2024-01-03", store.access("2024-01-03"))

    assert len(res.filled) == 1
    assert res.risk_rejected == []
    assert res.rejected == []
    assert res.risk_enabled is False
    assert [s["rule_id"] for s in res.shadow_rejections] == ["max_single_position"]
    assert res.to_dict()["risk"]["mode"] == "shadow"


def test_enabled_rejects_over_limit_buy(ledger):
    store = _store(
        make_bar(CODE, "2024-01-02", 10.0, 10.0, 9.9),
        make_bar(CODE, "2024-01-03", 10.0, 10.0, 10.0),
    )
    acc = ledger.create_account("拒单", 100_000.0)
    order_id = ledger.submit_order(acc, CODE, "buy", 2001, 10.0, "2024-01-02")

    res = _broker(ledger, RiskConfig(enabled=True)).settle(
        acc, "2024-01-03", store.access("2024-01-03")
    )

    assert res.filled == []
    assert res.risk_rejected and res.risk_rejected[0]["rule_id"] == "max_single_position"
    assert res.rejected[0]["reason"] == res.risk_rejected[0]["reason"]
    assert "0.2001" in res.rejected[0]["reason"] and "0.2000" in res.rejected[0]["reason"]
    assert ledger.order(order_id)["status"] == "rejected"
    assert ledger.positions(acc) == []


def test_drawdown_halt_blocks_open_but_allows_reducing_sell(ledger):
    store = _store(
        make_bar(CODE, "2024-01-02", 10.0, 10.0, 9.9),
        make_bar(CODE, "2024-01-03", 10.8, 10.8, 10.0),
        make_bar(CODE, "2024-01-04", 10.8, 10.8, 10.8),
        make_bar(OTHER, "2024-01-04", 10.0, 10.0, 10.0),
    )
    # 初始 100800：买入 1000 股 @10.8 后现金 90000，权益 100800，回撤 16%
    acc = ledger.create_account("回撤", 100_800.0)
    buy_id = ledger.submit_order(acc, CODE, "buy", 1000, 10.8, "2024-01-02")
    ledger.fill_order(buy_id, 10.8, "2024-01-03", fees=0.0)
    assert ledger.cash(acc) == pytest.approx(90_000.0)

    opening = ledger.submit_order(acc, OTHER, "buy", 100, 10.0, "2024-01-03")
    reducing = ledger.submit_order(acc, CODE, "sell", 500, 10.8, "2024-01-03")

    res = _broker(ledger, RiskConfig(enabled=True)).settle(
        acc, "2024-01-04", store.access("2024-01-04"), high_water=120_000.0
    )

    assert ledger.order(opening)["status"] == "rejected"
    assert ledger.order(reducing)["status"] == "filled"
    assert [r["order_id"] for r in res.risk_rejected] == [opening]
    assert res.risk_rejected[0]["rule_id"] == "max_drawdown_halt"
    assert [f.code for f in res.filled] == [CODE]


def test_stop_loss_flag_on_losing_sell(ledger):
    store = _store(
        make_bar(CODE, "2024-01-02", 10.0, 10.0, 9.9),
        make_bar(CODE, "2024-01-03", 10.0, 10.0, 10.0),
        # pre_close=9.0 → 跌停价 8.1，8.5 可正常卖出
        make_bar(CODE, "2024-01-04", 8.5, 8.5, 9.0),
    )
    acc = ledger.create_account("止损", 100_000.0)
    buy_id = ledger.submit_order(acc, CODE, "buy", 1000, 10.0, "2024-01-02")
    ledger.fill_order(buy_id, 10.0, "2024-01-03", fees=0.0)
    sell_id = ledger.submit_order(acc, CODE, "sell", 1000, 8.5, "2024-01-03")

    res = _broker(ledger, RiskConfig(enabled=True)).settle(
        acc, "2024-01-04", store.access("2024-01-04")
    )

    assert ledger.order(sell_id)["status"] == "filled"
    assert res.filled and res.filled[0].side == "sell"
    assert [f["order_id"] for f in res.stop_loss_flags] == [sell_id]
    assert res.to_dict()["risk"]["stop_loss_flags"][0]["rule_id"] == "stop_loss"


def test_disabled_to_dict_unchanged_without_activity(ledger, no_config_file):
    """默认关闭且无规则命中时，to_dict 与历史结构一致（无 risk 块）。"""
    store = _store(
        make_bar(CODE, "2024-01-02", 10.0, 10.0, 9.9),
        make_bar(CODE, "2024-01-03", 10.0, 10.0, 10.0),
    )
    acc = ledger.create_account("小仓", 100_000.0)
    ledger.submit_order(acc, CODE, "buy", 100, 10.0, "2024-01-02")

    res = _broker(ledger).settle(acc, "2024-01-03", store.access("2024-01-03"))

    assert set(res.to_dict()) == {"exec_date", "filled", "rejected", "cash"}


def test_gate_uses_order_date_when_present():
    """委托日优先：order_date 与 trade_date（成交日）不一致时按 order_date 判定。"""
    from risk.gate import order_date

    assert order_date({"order_date": "2024-01-02", "trade_date": "2024-01-05"}) == "2024-01-02"
    assert order_date({"order_date": None, "trade_date": "2024-01-02"}) == "2024-01-02"
    # 旧库无 order_date 列，回退 trade_date
    assert order_date({"trade_date": "2024-01-02"}) == "2024-01-02"


def test_filled_order_not_gated_again(ledger):
    """成交后 trade_date 改写成成交日，下一轮 settle 不会把已成交单当成新委托。"""
    store = _store(
        make_bar(CODE, "2024-01-02", 10.0, 10.0, 9.9),
        make_bar(CODE, "2024-01-03", 10.0, 10.0, 10.0),
        make_bar(CODE, "2024-01-04", 10.0, 10.0, 10.0),
    )
    acc = ledger.create_account("委托日", 100_000.0)
    order_id = ledger.submit_order(acc, CODE, "buy", 100, 10.0, "2024-01-02")

    first = _broker(ledger, RiskConfig(enabled=True)).settle(
        acc, "2024-01-03", store.access("2024-01-03")
    )
    assert [d["order_id"] for d in first.risk_decisions] == [order_id]
    assert ledger.order(order_id)["status"] == "filled"

    second = _broker(ledger, RiskConfig(enabled=True)).settle(
        acc, "2024-01-04", store.access("2024-01-04")
    )
    assert second.risk_decisions == []
    assert second.risk_rejected == []
    assert ledger.orders(acc)[0]["status"] == "filled"
