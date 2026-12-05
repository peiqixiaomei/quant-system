"""组合风控规则声明与判定（纯函数，不读写库）。"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

SEVERITIES = ("info", "low", "medium", "high")
EPS = 1e-9
_SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


@dataclass(frozen=True)
class RiskConfig:
    max_single_position: float = 0.20
    max_gross_exposure: float = 1.00
    max_drawdown_halt: float = 0.15
    stop_loss: float = 0.10
    enabled: bool = False


@dataclass(frozen=True)
class RiskDecision:
    allowed: bool
    rule_id: str | None
    reason: str
    severity: str
    checks: list[dict]


@dataclass(frozen=True)
class RiskRuleSpec:
    """一条风控规则的完整声明，风格对齐 alerts.base.RuleSpec。"""

    id: str
    name: str
    version: str
    condition: str
    params: dict[str, dict]
    severity: str
    action: str

    def validate(self) -> None:
        if not self.id or not self.name:
            raise ValueError("规则必须声明 id 与 name")
        if not _SEMVER.match(self.version):
            raise ValueError(f"{self.id}: version 需 x.y.z，收到 {self.version!r}")
        if self.severity not in SEVERITIES:
            raise ValueError(f"{self.id}: severity 非法 {self.severity!r}")
        if not self.condition or not self.action:
            raise ValueError(f"{self.id}: 必须声明 condition 与 action")
        for key, spec in self.params.items():
            if spec.get("type") != "float":
                raise ValueError(f"{self.id}.{key}: 仅支持 float 参数")
            value = spec.get("default")
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise ValueError(f"{self.id}.{key}: 缺少数值 default")
            low, high = spec.get("min"), spec.get("max")
            if low is None or high is None or not low <= value <= high:
                raise ValueError(f"{self.id}.{key}: default 必须落在 [min, max]")


def _limit_spec(default: float) -> dict:
    return {"type": "float", "default": default, "min": 0.0, "max": 10.0}


RULES: tuple[RiskRuleSpec, ...] = (
    RiskRuleSpec(
        id="max_single_position",
        name="单票集中度",
        version="1.0.0",
        condition="单票市值 / 组合权益 > limit",
        params={"limit": _limit_spec(0.20)},
        severity="high",
        action="reject_order",
    ),
    RiskRuleSpec(
        id="max_gross_exposure",
        name="总仓位上限",
        version="1.0.0",
        condition="建仓后总市值 / 权益 > limit",
        params={"limit": _limit_spec(1.00)},
        severity="high",
        action="reject_order",
    ),
    RiskRuleSpec(
        id="max_drawdown_halt",
        name="回撤熔断",
        version="1.0.0",
        condition="权益从滚动高点回撤 > limit",
        params={"limit": _limit_spec(0.15)},
        severity="high",
        action="halt_new_positions",
    ),
    RiskRuleSpec(
        id="stop_loss",
        name="个股止损",
        version="1.0.0",
        condition="单票浮亏 / 成本 > limit",
        params={"limit": _limit_spec(0.10)},
        severity="medium",
        action="force_exit_signal",
    ),
)
RULE_BY_ID = {r.id: r for r in RULES}
for _rule in RULES:
    _rule.validate()


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _call_or_value(obj: Any, name: str) -> float:
    value = _field(obj, name)
    return float(value() if callable(value) else value)


def _positions(portfolio: Any) -> dict[str, Any]:
    return dict(_field(portfolio, "positions", {}) or {})


def _position_value(position: Any) -> float:
    mv = _field(position, "market_value")
    if mv is not None:
        return float(mv)
    qty = float(_field(position, "qty", 0) or 0)
    price = float(_field(position, "last_price", 0.0) or 0.0)
    return qty * price


def _equity(portfolio: Any) -> float:
    return _call_or_value(portfolio, "equity")


def _gross(portfolio: Any) -> float:
    try:
        return _call_or_value(portfolio, "gross_exposure")
    except (AttributeError, TypeError):
        return sum(_position_value(p) for p in _positions(portfolio).values())


def _ratio(numerator: float, denominator: float) -> float:
    if denominator <= 0:
        return float("inf") if numerator > 0 else 0.0
    return numerator / denominator


def _check(rule: RiskRuleSpec, value: float | None, limit: float,
           triggered: bool, reason: str, applicable: bool = True) -> dict:
    return {
        "rule_id": rule.id,
        "name": rule.name,
        "version": rule.version,
        "condition": rule.condition,
        "severity": rule.severity,
        "action": rule.action,
        "value": None if value is None else round(float(value), 8),
        "limit": limit,
        "triggered": bool(triggered),
        "applicable": applicable,
        "reason": reason,
    }


def _order_fields(order: Any) -> tuple[str, str, int, float]:
    code = str(_field(order, "code", ""))
    side = str(_field(order, "side", "")).lower()
    qty = int(_field(order, "qty", 0) or 0)
    price = float(_field(order, "price", 0.0) or 0.0)
    return code, side, qty, price


def _stop_loss_check(portfolio: Any, config: RiskConfig,
                     code: str | None = None) -> dict:
    rule = RULE_BY_ID["stop_loss"]
    limit = config.stop_loss
    worst: tuple[float, str, float, float] | None = None
    for held_code, pos in _positions(portfolio).items():
        if code is not None and held_code != code:
            continue
        qty = int(_field(pos, "qty", 0) or 0)
        cost = float(_field(pos, "avg_cost", 0.0) or 0.0)
        price = float(_field(pos, "last_price", 0.0) or 0.0)
        if qty <= 0 or cost <= 0 or price <= 0:
            continue
        loss = (cost - price) / cost
        if worst is None or loss > worst[0]:
            worst = (loss, held_code, price, cost)
    if worst is None:
        return _check(rule, 0.0, limit, False, "无持仓或成本无效，止损不适用", False)
    loss, held_code, price, cost = worst
    triggered = loss > limit + EPS
    reason = (
        f"{held_code} 浮亏 {loss:.2%} > 阈值 {limit:.2%}"
        f"（实际 {loss:.4f} > {limit:.4f}，现价 {price:.4f}，成本 {cost:.4f}）"
        if triggered
        else f"{held_code} 浮亏 {loss:.2%} 未超过阈值 {limit:.2%}"
    )
    return _check(rule, loss, limit, triggered, reason)


def _drawdown_check(portfolio: Any, high_water: float | None,
                    config: RiskConfig) -> dict:
    rule = RULE_BY_ID["max_drawdown_halt"]
    limit = config.max_drawdown_halt
    equity = _equity(portfolio)
    if high_water is None or high_water <= 0:
        return _check(rule, None, limit, False, "未提供 high_water，回撤检查跳过", False)
    drawdown = max(0.0, (float(high_water) - equity) / float(high_water))
    triggered = drawdown > limit + EPS
    reason = (
        f"权益回撤 {drawdown:.2%} > 阈值 {limit:.2%}"
        f"（实际 {drawdown:.4f} > {limit:.4f}，权益 {equity:.2f}，高点 {high_water:.2f}）"
        if triggered
        else f"权益回撤 {drawdown:.2%} 未超过阈值 {limit:.2%}"
    )
    return _check(rule, drawdown, limit, triggered, reason)


def _decision(allowed: bool, rule_id: str | None, reason: str, severity: str,
              checks: list[dict]) -> RiskDecision:
    return RiskDecision(allowed=allowed, rule_id=rule_id, reason=reason,
                        severity=severity, checks=checks)


def _disabled(checks: list[dict]) -> RiskDecision:
    return _decision(True, None, "风控未启用（影子模式），全部放行", "info", checks)


def check_order(order: Any, portfolio: Any, config: RiskConfig,
                *, high_water: float | None = None) -> RiskDecision:
    """检查单笔订单；买入按建仓后仓位评估，卖出只做止损标记。"""
    code, side, qty, price = _order_fields(order)
    positions = _positions(portfolio)
    pos = positions.get(code)
    held = int(_field(pos, "qty", 0) or 0) if pos is not None else 0
    last_price = float(_field(pos, "last_price", 0.0) or 0.0) if pos else 0.0
    if price <= 0:
        price = last_price
    equity = _equity(portfolio)
    gross = _gross(portfolio)
    is_buy = side == "buy"
    is_open = is_buy or held <= 0

    single_rule = RULE_BY_ID["max_single_position"]
    if is_open and equity > 0:
        current_value = _position_value(pos) if pos is not None else 0.0
        post_value = current_value + (qty * price if is_buy else 0.0)
        single_value = _ratio(post_value, equity)
        single_hit = single_value > config.max_single_position + EPS
        single_reason = (
            f"{code} 单票集中度 {single_value:.2%} > 阈值 "
            f"{config.max_single_position:.2%}（实际 {single_value:.4f} > "
            f"{config.max_single_position:.4f}）"
            if single_hit
            else f"{code} 单票集中度 {single_value:.2%} 未超过阈值 "
            f"{config.max_single_position:.2%}"
        )
    else:
        single_value = None
        single_hit = False
        single_reason = "减仓/平仓不增加单票暴露，规则不适用"
    single_check = _check(single_rule, single_value, config.max_single_position,
                          single_hit, single_reason, is_open and equity > 0)

    gross_rule = RULE_BY_ID["max_gross_exposure"]
    if is_open and equity > 0:
        post_gross = gross + (qty * price if is_buy else 0.0)
        gross_value = _ratio(post_gross, equity)
        gross_hit = gross_value > config.max_gross_exposure + EPS
        gross_reason = (
            f"建仓后总仓位 {gross_value:.2%} > 阈值 "
            f"{config.max_gross_exposure:.2%}（实际 {gross_value:.4f} > "
            f"{config.max_gross_exposure:.4f}）"
            if gross_hit
            else f"建仓后总仓位 {gross_value:.2%} 未超过阈值 "
            f"{config.max_gross_exposure:.2%}"
        )
    else:
        gross_value = None
        gross_hit = False
        gross_reason = "减仓/平仓不增加总暴露，规则不适用"
    gross_check = _check(gross_rule, gross_value, config.max_gross_exposure,
                         gross_hit, gross_reason, is_open and equity > 0)

    drawdown_check = _drawdown_check(portfolio, high_water, config)
    if not is_open:
        drawdown_check = _check(
            RULE_BY_ID["max_drawdown_halt"], drawdown_check["value"],
            config.max_drawdown_halt, False,
            "平仓/减仓不受回撤熔断限制", False,
        )
    stop_check = _stop_loss_check(portfolio, config, code if code else None)
    checks = [single_check, gross_check, drawdown_check, stop_check]

    if not config.enabled:
        return _disabled(checks)
    for check in checks[:3]:
        if check["triggered"]:
            return _decision(False, check["rule_id"], check["reason"],
                             check["severity"], checks)
    if stop_check["triggered"]:
        return _decision(True, "stop_loss", stop_check["reason"],
                         stop_check["severity"], checks)
    return _decision(True, None, "全部风控规则通过", "info", checks)


def check_portfolio(portfolio: Any, high_water: float | None,
                    config: RiskConfig) -> list[RiskDecision]:
    """组合级检查：返回触发规则的决策；无触发返回一条通过决策。"""
    equity = _equity(portfolio)
    gross = _gross(portfolio)
    gross_ratio = _ratio(gross, equity)
    checks = [
        _check(RULE_BY_ID["max_single_position"], None, config.max_single_position,
               False, "单票规则需逐笔订单评估", False),
        _check(RULE_BY_ID["max_gross_exposure"], gross_ratio,
               config.max_gross_exposure,
               gross_ratio > config.max_gross_exposure + EPS,
               f"当前总仓位 {gross_ratio:.2%} / 阈值 "
               f"{config.max_gross_exposure:.2%}"),
        _drawdown_check(portfolio, high_water, config),
        _stop_loss_check(portfolio, config),
    ]
    if not config.enabled:
        return [_disabled(checks)]
    triggered = [c for c in checks if c["triggered"]]
    if not triggered:
        return [_decision(True, None, "全部风控规则通过", "info", checks)]
    return [
        _decision(False, c["rule_id"], c["reason"], c["severity"], checks)
        for c in triggered
    ]
