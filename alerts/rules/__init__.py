"""内置规则注册表。

每条规则一个类，``spec`` 是完整声明（id/名称/条件/依赖/参数/严重度/why）。
新增规则只需实现 ``Rule`` 并在此注册；引擎不感知具体规则。
"""
from __future__ import annotations

from alerts.base import AlertError, Rule
from alerts.rules.flow_rules import AbnormalTurnover, StDesignation, StRemoval
from alerts.rules.limit_rules import HighPositionZhaban, StreakHeightFirst
from alerts.rules.market_rules import LimitDownSurge, LimitUpSurge

_REGISTRY: dict[str, Rule] = {}


def register(rule: Rule) -> Rule:
    rule.validate_declarations()
    rid = rule.spec.id
    if rid in _REGISTRY:
        raise AlertError(f"规则 id 重复: {rid}")
    _REGISTRY[rid] = rule
    return rule


def get(rule_id: str) -> Rule:
    if rule_id not in _REGISTRY:
        raise KeyError(f"未知规则 {rule_id!r}，可用: {sorted(_REGISTRY)}")
    return _REGISTRY[rule_id]


def all_rules() -> dict[str, Rule]:
    return dict(_REGISTRY)


def describe_all() -> list[dict]:
    return [r.describe() for r in _REGISTRY.values()]


register(HighPositionZhaban())
register(StreakHeightFirst())
register(StDesignation())
register(StRemoval())
register(AbnormalTurnover())
register(LimitDownSurge())
register(LimitUpSurge())
