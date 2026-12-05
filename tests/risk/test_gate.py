"""下单闸门：影子模式不写库、超限拒单、回撤熔断只拦开仓。"""
from __future__ import annotations

import sqlite3

import pytest

from paper.ledger import Ledger
from paper.migrations import migrate_order_dates
from paper.store import SCHEMA
from risk.gate import evaluate_orders, gate_orders
from risk.rules import RiskConfig

CODE = "600000.SH"
OTHER = "000001.SZ"


@pytest.fixture()
def ledger() -> Ledger:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    migrate_order_dates(conn)
    yield Ledger(conn)
    conn.close()


def _statuses(ledger: Ledger, account_id: str) -> dict[str, str]:
    return {o["order_id"]: o["status"] for o in ledger.orders(account_id)}


def test_disabled_gate_rejects_nothing_and_writes_nothing(ledger):
    acc = ledger.create_account("影子", 100_000.0)
    over_limit = ledger.submit_order(acc, CODE, "buy", 5000, 10.0, "2024-01-02")
    closing = ledger.submit_order(acc, CODE, "sell", 100, 10.0, "2024-01-02")

    rejected = gate_orders(ledger, acc, "2024-01-03", RiskConfig(enabled=False))

    assert rejected == []
    assert _statuses(ledger, acc) == {
        over_limit: "pending",
        closing: "pending",
    }
    assert ledger.conn.execute("PRAGMA database_list").fetchone()[2] == ""


def test_enabled_gate_rejects_over_limit_buy_with_reason(ledger):
    acc = ledger.create_account("拒单", 100_000.0)
    order_id = ledger.submit_order(acc, CODE, "buy", 5000, 10.0, "2024-01-02")

    rejected = gate_orders(ledger, acc, "2024-01-03", RiskConfig(enabled=True))

    assert ledger.order(order_id)["status"] == "rejected"
    assert len(rejected) == 1
    item = rejected[0]
    assert item["order_id"] == order_id
    assert item["rule_id"] == "max_single_position"
    assert item["severity"] == "high"
    assert "0.5000" in item["reason"] and "0.2000" in item["reason"]
    assert item["checks"]


def test_drawdown_halt_rejects_new_open_but_allows_reducing_sell(ledger):
    acc = ledger.create_account("回撤", 100_000.0)
    buy_id = ledger.submit_order(acc, CODE, "buy", 1000, 10.0, "2024-01-02")
    ledger.fill_order(buy_id, 10.0, "2024-01-02", fees=0.0)
    assert ledger.cash(acc) == pytest.approx(90_000.0)

    opening = ledger.submit_order(acc, OTHER, "buy", 100, 10.0, "2024-01-03")
    reducing = ledger.submit_order(acc, CODE, "sell", 500, 10.0, "2024-01-03")

    rejected = gate_orders(
        ledger, acc, "2024-01-04", RiskConfig(enabled=True), high_water=120_000.0
    )

    assert ledger.order(opening)["status"] == "rejected"
    assert ledger.order(reducing)["status"] == "pending"
    assert [r["order_id"] for r in rejected] == [opening]
    assert rejected[0]["rule_id"] == "max_drawdown_halt"
    assert "0.1667" in rejected[0]["reason"] and "0.1500" in rejected[0]["reason"]


def test_evaluate_orders_shadow_mode_records_would_reject(ledger):
    """enabled=False：全部放行、不写库，但 shadow_rejections 记录超限买单。"""
    acc = ledger.create_account("影子明细", 100_000.0)
    order_id = ledger.submit_order(acc, CODE, "buy", 5000, 10.0, "2024-01-02")

    gate = evaluate_orders(ledger, acc, "2024-01-03", RiskConfig(enabled=False))

    assert gate.rejected == []
    assert ledger.order(order_id)["status"] == "pending"
    assert len(gate.shadow_rejections) == 1
    shadow = gate.shadow_rejections[0]
    assert shadow["order_id"] == order_id
    assert shadow["rule_id"] == "max_single_position"
    assert "0.5000" in shadow["reason"] and "0.2000" in shadow["reason"]
    assert gate.decisions and gate.decisions[0]["allowed"] is True


def test_evaluate_orders_records_stop_loss_flag(ledger):
    """卖出亏损 15% 时止损规则触发但放行，写入 stop_loss_flags。"""
    acc = ledger.create_account("止损", 100_000.0)
    buy_id = ledger.submit_order(acc, CODE, "buy", 1000, 10.0, "2024-01-02")
    ledger.fill_order(buy_id, 10.0, "2024-01-02", fees=0.0)
    sell_id = ledger.submit_order(acc, CODE, "sell", 1000, 8.5, "2024-01-03")

    gate = evaluate_orders(ledger, acc, "2024-01-04", RiskConfig(enabled=True))

    assert gate.rejected == []
    assert ledger.order(sell_id)["status"] == "pending"
    assert [f["order_id"] for f in gate.stop_loss_flags] == [sell_id]
    assert gate.stop_loss_flags[0]["rule_id"] == "stop_loss"
    assert gate.stop_loss_flags[0]["checks"]
