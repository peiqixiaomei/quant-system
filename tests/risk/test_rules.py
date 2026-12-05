"""四条风控规则的阈值边界、影子模式与纯函数性。"""
from __future__ import annotations

import sqlite3

import pytest

from engine.portfolio import Portfolio, Position
from risk.rules import RiskConfig, check_order

ON = RiskConfig(enabled=True)


def _pf(cash: float, positions: dict[str, Position] | None = None) -> Portfolio:
    return Portfolio(initial_cash=cash, cash=cash, positions=positions or {})


def _buy(qty: int, price: float = 10.0, code: str = "600000.SH") -> dict:
    return {"code": code, "side": "buy", "qty": qty, "price": price}


def _sell(qty: int, price: float, code: str = "600000.SH") -> dict:
    return {"code": code, "side": "sell", "qty": qty, "price": price}


def _check(decision, rule_id: str) -> dict:
    return next(c for c in decision.checks if c["rule_id"] == rule_id)


def test_single_position_exactly_at_limit_does_not_trigger():
    decision = check_order(_buy(2000), _pf(100_000.0), ON)
    check = _check(decision, "max_single_position")
    assert check["value"] == pytest.approx(0.20)
    assert check["triggered"] is False
    assert decision.allowed is True


def test_single_position_above_limit_rejects_with_values():
    decision = check_order(_buy(2001), _pf(100_000.0), ON)
    check = _check(decision, "max_single_position")
    assert check["triggered"] is True
    assert decision.allowed is False
    assert decision.rule_id == "max_single_position"
    assert "0.2001" in decision.reason and "0.2000" in decision.reason


def test_gross_exposure_exactly_at_limit_does_not_trigger():
    held = {"600000.SH": Position("600000.SH", qty=9000, avg_cost=10.0, last_price=10.0)}
    decision = check_order(_buy(1000, code="000001.SZ"), _pf(10_000.0, held), ON)
    check = _check(decision, "max_gross_exposure")
    assert check["value"] == pytest.approx(1.0)
    assert check["triggered"] is False
    assert decision.allowed is True


def test_gross_exposure_above_limit_rejects():
    held = {"600000.SH": Position("600000.SH", qty=9000, avg_cost=10.0, last_price=10.0)}
    decision = check_order(_buy(1001, code="000001.SZ"), _pf(10_000.0, held), ON)
    check = _check(decision, "max_gross_exposure")
    assert check["triggered"] is True
    assert decision.allowed is False
    assert decision.rule_id == "max_gross_exposure"
    assert "1.0001" in decision.reason and "1.0000" in decision.reason


def test_drawdown_exactly_at_limit_does_not_trigger():
    decision = check_order(_buy(100), _pf(85_000.0), ON, high_water=100_000.0)
    check = _check(decision, "max_drawdown_halt")
    assert check["value"] == pytest.approx(0.15)
    assert check["triggered"] is False
    assert decision.allowed is True


def test_drawdown_above_limit_blocks_opening():
    decision = check_order(_buy(100), _pf(84_999.0), ON, high_water=100_000.0)
    check = _check(decision, "max_drawdown_halt")
    assert check["triggered"] is True
    assert decision.allowed is False
    assert decision.rule_id == "max_drawdown_halt"
    assert "0.1500" in decision.reason and "0.1500" in decision.reason


def test_drawdown_halt_allows_closing_but_marks_stop_loss():
    held = {"600000.SH": Position("600000.SH", qty=1000, avg_cost=10.0, last_price=8.0)}
    decision = check_order(_sell(1000, 8.0), _pf(20_000.0, held), ON,
                           high_water=100_000.0)
    drawdown = _check(decision, "max_drawdown_halt")
    assert drawdown["triggered"] is False
    assert drawdown["applicable"] is False
    assert decision.allowed is True
    assert decision.rule_id == "stop_loss"
    assert _check(decision, "stop_loss")["triggered"] is True


def test_stop_loss_exactly_at_limit_does_not_trigger():
    held = {"600000.SH": Position("600000.SH", qty=1000, avg_cost=10.0, last_price=9.0)}
    decision = check_order(_sell(1000, 9.0), _pf(90_000.0, held), ON)
    check = _check(decision, "stop_loss")
    assert check["value"] == pytest.approx(0.10)
    assert check["triggered"] is False
    assert decision.allowed is True
    assert decision.rule_id is None


def test_stop_loss_above_limit_flags_forced_exit():
    held = {"600000.SH": Position("600000.SH", qty=1000, avg_cost=10.0, last_price=8.999)}
    decision = check_order(_sell(1000, 8.999), _pf(90_000.0, held), ON)
    check = _check(decision, "stop_loss")
    assert check["triggered"] is True
    assert decision.allowed is True
    assert decision.rule_id == "stop_loss"
    assert "0.1001" in decision.reason and "0.1000" in decision.reason


def test_disabled_allows_everything_but_returns_checks():
    held = {"600000.SH": Position("600000.SH", qty=1000, avg_cost=10.0, last_price=5.0)}
    config = RiskConfig(enabled=False)
    decision = check_order(_buy(100_000), _pf(1_000.0, held), config,
                           high_water=1_000_000.0)
    assert decision.allowed is True
    assert decision.rule_id is None
    assert len(decision.checks) == 4
    assert any(c["triggered"] for c in decision.checks)
    assert {c["rule_id"] for c in decision.checks} == {
        "max_single_position", "max_gross_exposure",
        "max_drawdown_halt", "stop_loss",
    }


def test_check_order_is_pure_and_never_opens_sqlite(monkeypatch):
    def _boom(*args, **kwargs):
        raise AssertionError("check_order 不得打开 sqlite")

    monkeypatch.setattr(sqlite3, "connect", _boom)
    held = {"600000.SH": Position("600000.SH", qty=1000, avg_cost=10.0, last_price=9.0)}
    pf = _pf(90_000.0, held)
    first = check_order(_buy(1000), pf, ON, high_water=100_000.0)
    second = check_order(_buy(1000), pf, ON, high_water=100_000.0)
    assert first == second
    assert first.checks == second.checks
    assert pf.cash == 90_000.0 and pf.positions["600000.SH"].qty == 1000
