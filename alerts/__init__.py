"""收盘后批量预警引擎（alerts）。

设计口径见 ``alerts/README.md``：
- 规则声明式定义（``RuleSpec``），引擎按交易日批量评估；
- 防未来函数：评估只通过 ``Context`` 取数，任何 ``trade_date > as_of`` 的数据
  都会抛 ``AsOfViolation``；
- 幂等落库：``alerts/schema.sql``，按 ``(rule_id, trade_date, symbol, evidence_key)``
  唯一约束 upsert，同一天重跑结果一致。

只做收盘后批量预警，不做盘中轮询、不做实时推送。
"""
from alerts.base import (
    DISCLAIMER,
    Alert,
    AlertDraft,
    AlertError,
    AsOfViolation,
    DeclarationError,
    ParamError,
    RuleSpec,
)
from alerts.rules import all_rules, describe_all, get

__all__ = [
    "DISCLAIMER",
    "Alert",
    "AlertDraft",
    "AlertError",
    "AsOfViolation",
    "DeclarationError",
    "ParamError",
    "RuleSpec",
    "all_rules",
    "describe_all",
    "get",
]
