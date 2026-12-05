"""预警规则声明与实例（基类 / 校验 / 参数解析）。

设计目标：
- **声明式**：每条规则的 id、名称、触发条件、数据依赖、参数、严重度、as-of 口径
  都写在 ``RuleSpec`` 里，引擎只负责按交易日批量调度，规则里不堆散装 if-else。
- **可核对**：``condition`` 是触发条件的人可读文本，测试逐条对照实现。
- **防未来函数**：规则只通过 ``MarketContext`` 取数，``as_of`` 之后的数据在
  context 层直接抛 ``AsOfViolation``。
"""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

DISCLAIMER = "研究参考 · 不可执行 · 未回测"

# 严重度：info 仅记录；low 关注；medium 需要复核；high 需要行动/风控。
SEVERITIES = ("info", "low", "medium", "high")
SEVERITY_RANK = {s: i for i, s in enumerate(SEVERITIES)}

_ID = re.compile(r"^[a-z][a-z0-9_]*$")
_SEMVER = re.compile(r"^\d+\.\d+\.\d+$")

_PARAM_TYPES = {"int", "float", "bool", "str"}


class AlertError(Exception):
    """预警框架异常基类。"""


class DeclarationError(AlertError):
    """规则声明缺失或非法。"""


class ParamError(AlertError):
    """规则参数不合法。"""


class AsOfViolation(AlertError):
    """访问了 as_of 之后的数据（未来函数）。"""


@dataclass(frozen=True)
class RuleSpec:
    """一条预警规则的完整声明。"""

    id: str
    name: str
    version: str
    severity: str
    condition: str            # 触发条件（人可读，测试对照实现）
    why: str                  # 为什么对交易者有用
    inputs: tuple[dict, ...]  # 数据依赖：[{"dataset": "stock_daily", "fields": [...]}]
    params: dict[str, dict]
    as_of_rule: str
    evidence_fields: tuple[str, ...] = ()
    scope: str = "symbol"     # symbol（个股）| market（市场级）
    status: str = "active"    # active | watch | retired（回放后据实标注）

    def validate(self) -> None:
        if not _ID.match(self.id):
            raise DeclarationError(f"规则 id 非法（需 snake_case）: {self.id!r}")
        if not self.name:
            raise DeclarationError(f"{self.id}: 缺少 name")
        if not _SEMVER.match(self.version):
            raise DeclarationError(f"{self.id}: version 需 x.y.z，收到 {self.version!r}")
        if self.severity not in SEVERITIES:
            raise DeclarationError(f"{self.id}: severity 非法 {self.severity!r}")
        if self.scope not in ("symbol", "market"):
            raise DeclarationError(f"{self.id}: scope 非法 {self.scope!r}")
        if self.status not in ("active", "watch", "retired"):
            raise DeclarationError(f"{self.id}: status 非法 {self.status!r}")
        if not self.condition or not self.why:
            raise DeclarationError(f"{self.id}: 必须声明 condition 与 why")
        if not self.inputs:
            raise DeclarationError(f"{self.id}: 必须声明 inputs")
        if not self.as_of_rule:
            raise DeclarationError(f"{self.id}: 必须声明 as_of_rule")
        for key, spec in self.params.items():
            if spec.get("type") not in _PARAM_TYPES:
                raise DeclarationError(f"{self.id}.{key}: 参数 type 非法")
            if "default" not in spec:
                raise DeclarationError(f"{self.id}.{key}: 参数缺少 default")
            self._check_value(key, spec, spec["default"])

    @staticmethod
    def _check_value(key: str, spec: dict, value: Any) -> Any:
        kind = spec["type"]
        try:
            if kind == "int":
                if isinstance(value, bool):
                    raise ValueError
                value = int(value)
            elif kind == "float":
                if isinstance(value, bool):
                    raise ValueError
                value = float(value)
            elif kind == "bool":
                if isinstance(value, str):
                    value = value.strip().lower() in ("1", "true", "yes", "on")
                else:
                    value = bool(value)
            elif kind == "str":
                value = str(value)
        except (TypeError, ValueError) as exc:
            raise ParamError(f"{key} 需要 {kind}，收到 {value!r}") from exc
        if kind in ("int", "float"):
            if "min" in spec and value < spec["min"]:
                raise ParamError(f"{key}={value} 小于下限 {spec['min']}")
            if "max" in spec and value > spec["max"]:
                raise ParamError(f"{key}={value} 大于上限 {spec['max']}")
        choices = spec.get("choices")
        if choices and value not in choices:
            raise ParamError(f"{key}={value!r} 不在 {choices}")
        return value


@dataclass(frozen=True, slots=True)
class AlertDraft:
    """规则产出的单条预警（尚未落库）。"""

    symbol: str
    reason: str
    evidence: dict[str, Any]
    evidence_key: str
    severity: str | None = None


@dataclass(frozen=True)
class Alert:
    """落库形态的预警。"""

    rule_id: str
    rule_version: str
    trade_date: str
    symbol: str
    severity: str
    evidence_key: str
    reason: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "rule_version": self.rule_version,
            "trade_date": self.trade_date,
            "symbol": self.symbol,
            "severity": self.severity,
            "evidence_key": self.evidence_key,
            "reason": self.reason,
            "evidence": self.evidence,
        }


class Rule(ABC):
    """规则基类：声明 ``spec``，实现 ``scan``。"""

    spec: RuleSpec

    def validate_declarations(self) -> None:
        if not isinstance(self.spec, RuleSpec):
            raise DeclarationError(f"{type(self).__name__}: 必须提供 RuleSpec")
        self.spec.validate()

    def resolve_params(self, overrides: dict[str, Any] | None) -> dict[str, Any]:
        params = {
            key: RuleSpec._check_value(key, spec, spec["default"])
            for key, spec in self.spec.params.items()
        }
        for key, value in (overrides or {}).items():
            if key not in self.spec.params:
                raise ParamError(f"{self.spec.id}: 未知参数 {key!r}")
            params[key] = RuleSpec._check_value(key, self.spec.params[key], value)
        return params

    @abstractmethod
    def scan(self, ctx: Any, trade_date: str, params: dict[str, Any]) -> list[AlertDraft]:
        """返回当日命中的预警草稿；不得访问 ``trade_date`` 之后的数据。"""

    def evaluate(
        self, ctx: Any, trade_date: str, overrides: dict[str, Any] | None = None
    ) -> list[Alert]:
        self.validate_declarations()
        if getattr(ctx, "as_of", None) != trade_date:
            raise AsOfViolation(
                f"ctx.as_of={getattr(ctx, 'as_of', None)!r} 必须等于 trade_date={trade_date!r}"
            )
        params = self.resolve_params(overrides)
        drafts = self.scan(ctx, trade_date, params)
        out: list[Alert] = []
        for d in drafts:
            if not d.reason:
                raise AlertError(f"{self.spec.id}/{d.symbol}: 缺少 reason")
            if not d.evidence_key:
                raise AlertError(f"{self.spec.id}/{d.symbol}: 缺少 evidence_key")
            out.append(
                Alert(
                    rule_id=self.spec.id,
                    rule_version=self.spec.version,
                    trade_date=trade_date,
                    symbol=d.symbol,
                    severity=d.severity or self.spec.severity,
                    evidence_key=d.evidence_key,
                    reason=d.reason,
                    evidence=dict(d.evidence),
                )
            )
        out.sort(key=lambda a: (-SEVERITY_RANK[a.severity], a.symbol, a.evidence_key))
        return out

    def describe(self) -> dict[str, Any]:
        self.validate_declarations()
        s = self.spec
        return {
            "id": s.id,
            "name": s.name,
            "version": s.version,
            "severity": s.severity,
            "scope": s.scope,
            "condition": s.condition,
            "why": s.why,
            "inputs": list(s.inputs),
            "params": s.params,
            "as_of_rule": s.as_of_rule,
            "evidence_fields": list(s.evidence_fields),
            "status": s.status,
            "disclaimer": DISCLAIMER,
        }
