"""信号框架基类（B2 / T5）。

契约来源：``contracts/signal-spec.md`` v0.1。
所有信号必须声明 id/name/version/inputs/params/as_of_rule/output/sample_gate/
disclaimer/status，未声明或声明非法时拒绝运行。

防未来函数：信号只通过 ``view`` 取数，``view`` 自带 ``as_of``；任何返回行
``trade_date > as_of`` 都会在 ``guard_as_of`` 处抛 ``AsOfViolation``。
"""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

DISCLAIMER = "研究参考 · 不可执行 · 未回测"
VALID_STATUS = {"draft", "backtested", "retired"}
VALID_DIRECTION = {-1, 0, 1}

_SEMVER = re.compile(r"^\d+\.\d+\.\d+$")
_ID = re.compile(r"^[a-z][a-z0-9_]*$")


class SignalError(Exception):
    """信号框架异常基类。"""


class AsOfViolation(SignalError):
    """数据越过 as-of 时点（未来函数）。"""


class ParamError(SignalError):
    """参数不合法。"""


class DeclarationError(SignalError):
    """信号声明缺失或非法。"""


class DataUnavailable(SignalError):
    """所需数据集/字段在库内不可得。"""


@dataclass(frozen=True)
class Bar:
    """个股日线一行（字段与 contracts/data-dictionary.md 对齐）。"""

    code: str
    trade_date: str
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    pre_close: float | None
    volume: float | None
    pct_chg: float | None = None
    turnover: float | None = None
    is_limit_up: bool | None = None
    is_limit_down: bool | None = None


@dataclass(frozen=True)
class LimitUpRow:
    """涨停池一行。"""

    code: str
    trade_date: str
    board_count: int | None


@dataclass(frozen=True)
class SignalResult:
    """单条命中。"""

    code: str
    trade_date: str
    direction: int
    score: float | None
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "trade_date": self.trade_date,
            "direction": self.direction,
            "score": self.score,
            "reason": self.reason,
        }


@dataclass
class RunResult:
    """一次运行的完整输出。"""

    signal_id: str
    signal_version: str
    trade_date: str
    status: str
    disclaimer: str
    params: dict[str, Any]
    results: list[SignalResult] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "signal_id": self.signal_id,
            "signal_version": self.signal_version,
            "trade_date": self.trade_date,
            "status": self.status,
            "disclaimer": self.disclaimer,
            "params": self.params,
            "count": len(self.results),
            "results": [r.to_dict() for r in self.results],
            "meta": self.meta,
        }


def _date_of(row: Any) -> str:
    if isinstance(row, Bar) or isinstance(row, LimitUpRow):
        return row.trade_date
    if isinstance(row, dict):
        return str(row["trade_date"])
    return str(row.trade_date)


def guard_as_of(rows: Iterable[Any], as_of: str, source: str = "bars") -> None:
    """拒绝任何 ``trade_date > as_of`` 的行。

    这是防未来函数的最后一道闸：即使数据层漏加 WHERE，信号侧也会拒绝。
    """
    for row in rows:
        d = _date_of(row)
        if d > as_of:
            raise AsOfViolation(
                f"{source} 含未来数据 {d} > as_of {as_of}，拒绝计算"
            )


class Signal(ABC):
    """信号基类。子类以类属性声明契约，实现 ``evaluate``。"""

    id: str = ""
    name: str = ""
    version: str = ""
    inputs: list[dict[str, Any]] = []
    params: dict[str, dict[str, Any]] = {}
    as_of_rule: str = ""
    output: dict[str, Any] = {}
    sample_gate: int = 1
    disclaimer: str = DISCLAIMER
    status: str = "draft"

    # ------------------------------------------------------------------ 声明
    def validate_declarations(self) -> None:
        """强制声明齐全且合法。"""
        missing = [
            attr
            for attr in (
                "id", "name", "version", "inputs", "params",
                "as_of_rule", "output", "sample_gate",
            )
            if not getattr(self, attr)
        ]
        if missing:
            raise DeclarationError(f"{type(self).__name__} 缺少声明: {missing}")
        if not _ID.match(self.id):
            raise DeclarationError(f"id 必须 snake_case: {self.id!r}")
        if not _SEMVER.match(self.version):
            raise DeclarationError(f"version 必须是 semver: {self.version!r}")
        if self.status not in VALID_STATUS:
            raise DeclarationError(f"status 非法: {self.status!r}")
        if self.disclaimer != DISCLAIMER:
            raise DeclarationError(
                f"disclaimer 必须固定为 {DISCLAIMER!r}，实际 {self.disclaimer!r}"
            )
        if not isinstance(self.sample_gate, int) or self.sample_gate < 0:
            raise DeclarationError("sample_gate 必须是非负整数")
        if "direction" not in self.output or "reason" not in self.output:
            raise DeclarationError("output 必须声明 direction 与 reason")
        for pname, spec in self.params.items():
            if "type" not in spec or "default" not in spec:
                raise DeclarationError(f"参数 {pname} 缺少 type/default")

    # ------------------------------------------------------------------ 参数
    def resolve_params(self, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
        overrides = dict(overrides or {})
        unknown = set(overrides) - set(self.params)
        if unknown:
            raise ParamError(f"未知参数: {sorted(unknown)}")
        resolved: dict[str, Any] = {}
        for name, spec in self.params.items():
            raw = overrides.get(name, spec["default"])
            typ = spec["type"]
            try:
                if typ == "int":
                    val: Any = int(raw)
                elif typ == "float":
                    val = float(raw)
                elif typ == "bool":
                    if isinstance(raw, bool):
                        val = raw
                    elif isinstance(raw, str):
                        if raw.lower() not in ("true", "false"):
                            raise ValueError
                        val = raw.lower() == "true"
                    else:
                        val = bool(raw)
                elif typ == "str":
                    val = str(raw)
                else:
                    raise DeclarationError(f"参数 {name} 类型未知: {typ}")
            except (TypeError, ValueError) as exc:
                raise ParamError(f"参数 {name}={raw!r} 无法转成 {typ}") from exc
            choices = spec.get("choices")
            if choices is not None and val not in choices:
                raise ParamError(f"参数 {name}={val!r} 不在 {choices}")
            if "min" in spec and val < spec["min"]:
                raise ParamError(f"参数 {name}={val} < min {spec['min']}")
            if "max" in spec and val > spec["max"]:
                raise ParamError(f"参数 {name}={val} > max {spec['max']}")
            resolved[name] = val
        return resolved

    # ------------------------------------------------------------------ 运行
    def run(
        self,
        view: Any,
        trade_date: str,
        overrides: dict[str, Any] | None = None,
    ) -> RunResult:
        """校验声明 -> 校验 as-of -> 计算 -> 校验输出。"""
        self.validate_declarations()
        if getattr(view, "as_of", None) != trade_date:
            raise AsOfViolation(
                f"view.as_of={getattr(view, 'as_of', None)!r} 必须等于 "
                f"trade_date={trade_date!r}"
            )
        params = self.resolve_params(overrides)
        try:
            results, meta = self.evaluate(view, trade_date, params)
        except DataUnavailable as exc:
            return RunResult(
                signal_id=self.id,
                signal_version=self.version,
                trade_date=trade_date,
                status="data_unavailable",
                disclaimer=self.disclaimer,
                params=params,
                results=[],
                meta={"error": str(exc)},
            )

        status = meta.pop("status", "ok")
        for r in results:
            if r.direction not in VALID_DIRECTION:
                raise SignalError(f"direction 非法: {r.direction}")
            if r.score is not None and not (0.0 <= r.score <= 1.0):
                raise SignalError(f"score 越界: {r.score}")
            if not r.reason:
                raise SignalError(f"{r.code} 缺少 reason")
        results.sort(key=lambda r: (-(r.score or 0.0), r.code))
        return RunResult(
            signal_id=self.id,
            signal_version=self.version,
            trade_date=trade_date,
            status=status,
            disclaimer=self.disclaimer,
            params=params,
            results=results,
            meta=meta,
        )

    @abstractmethod
    def evaluate(
        self, view: Any, trade_date: str, params: dict[str, Any]
    ) -> tuple[list[SignalResult], dict[str, Any]]:
        """返回 (命中列表, meta)。meta 可含 ``status`` 覆盖默认 ok。"""

    # ------------------------------------------------------------------ 描述
    def describe(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "inputs": self.inputs,
            "params": self.params,
            "as_of_rule": self.as_of_rule,
            "output": self.output,
            "sample_gate": self.sample_gate,
            "disclaimer": self.disclaimer,
            "status": self.status,
        }


def mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def rolling_mean(values: Sequence[float], window: int, end: int) -> float | None:
    """``values[end-window+1 : end+1]`` 的均值（含 end），不足返回 None。"""
    start = end - window + 1
    if start < 0 or end >= len(values):
        return None
    return mean(values[start : end + 1])
