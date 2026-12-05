"""风控配置的读写（JSON 文件）。

开关来源只有一个：JSON 配置文件。路径优先级：

1. 环境变量 `QUANT_RISK_CONFIG`
2. 仓库内 `data/risk_config.json`

文件不存在时返回默认 `RiskConfig()`，即 `enabled=False` 的影子模式。后端
`PUT /risk/config` 与 `Broker.settle` 读写同一份文件，所以改文件/调接口立即生效。
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from risk.rules import RiskConfig

log = logging.getLogger(__name__)

FIELDS = (
    "max_single_position",
    "max_gross_exposure",
    "max_drawdown_halt",
    "stop_loss",
    "enabled",
)
_THRESHOLDS = FIELDS[:-1]
_ALLOWED = set(FIELDS)


def default_config_path() -> Path:
    raw = os.environ.get("QUANT_RISK_CONFIG")
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parents[1] / "data" / "risk_config.json"


def config_to_dict(config: RiskConfig) -> dict:
    return {
        "max_single_position": float(config.max_single_position),
        "max_gross_exposure": float(config.max_gross_exposure),
        "max_drawdown_halt": float(config.max_drawdown_halt),
        "stop_loss": float(config.stop_loss),
        "enabled": bool(config.enabled),
    }


def config_from_dict(data: dict) -> RiskConfig:
    """校验并构造 `RiskConfig`；未知字段或非法取值抛 `ValueError`。

    缺省字段沿用 `RiskConfig` 默认值，便于配置文件只写需要覆盖的项。
    """
    if not isinstance(data, dict):
        raise ValueError(f"风控配置必须是 JSON 对象，收到 {type(data).__name__}")
    unknown = set(data) - _ALLOWED
    if unknown:
        raise ValueError(f"未知风控配置字段: {sorted(unknown)}")
    values: dict = {}
    if "enabled" in data:
        enabled = data["enabled"]
        if not isinstance(enabled, bool):
            raise ValueError(f"enabled 必须是 bool，收到 {enabled!r}")
        values["enabled"] = enabled
    for key in _THRESHOLDS:
        if key not in data:
            continue
        value = data[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{key} 必须是数值，收到 {value!r}")
        value = float(value)
        if not 0.0 <= value <= 10.0:
            raise ValueError(f"{key} 必须在 [0, 10] 内，收到 {value}")
        values[key] = value
    return RiskConfig(**values)


def load_config(path: str | Path | None = None) -> RiskConfig:
    """读取配置文件；不存在返回默认配置，非法内容记 warning 后回退默认值。"""
    target = Path(path) if path is not None else default_config_path()
    if not target.is_file():
        return RiskConfig()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return config_from_dict(data)
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        log.warning("风控配置读取失败，回退默认值（影子模式）: %s: %s", target, exc)
        return RiskConfig()


def save_config(config: RiskConfig, path: str | Path | None = None) -> Path:
    """原子写入配置文件（先写 `.tmp` 再 `os.replace`），返回实际路径。"""
    target = Path(path) if path is not None else default_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    payload = json.dumps(config_to_dict(config), ensure_ascii=False, indent=2)
    tmp.write_text(payload + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return target
