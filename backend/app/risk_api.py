"""风控配置与状态接口（契约 v0.7）。

- `GET /risk/config` / `PUT /risk/config`：读写 `risk.config` 管理的同一份 JSON
  配置文件（`QUANT_RISK_CONFIG` 或默认 `data/risk_config.json`）。
- `GET /risk/status`：配置模式 + 四条规则声明；传 `account_id` 时附带账户级
  近似权益与组合级决策。

`equity` / `gross_exposure` 用「现金 + 持仓成本」估算，不是实时估值（`paper_position`
没有最新价，行情库与业务库分离），文档与契约都标注了这一点。
"""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from risk.config import (
    default_config_path,
    load_config,
    save_config,
)
from risk.gate import portfolio_from_ledger
from risk.rules import RULES, RiskConfig, check_portfolio

router = APIRouter(prefix="/risk", tags=["risk"])

_MODE = {True: "enforce", False: "shadow"}


class RiskConfigPatch(BaseModel):
    """PUT /risk/config 的部分更新；未知字段一律 422。"""

    model_config = ConfigDict(extra="forbid")

    max_single_position: float | None = Field(None, ge=0, le=10)
    max_gross_exposure: float | None = Field(None, ge=0, le=10)
    max_drawdown_halt: float | None = Field(None, ge=0, le=10)
    stop_loss: float | None = Field(None, ge=0, le=10)
    enabled: bool | None = Field(None, strict=True)


def _config_path() -> Path:
    return default_config_path()


def _config_payload(config: RiskConfig, path: Path) -> dict:
    return {
        "enabled": bool(config.enabled),
        "mode": _MODE[bool(config.enabled)],
        "max_single_position": float(config.max_single_position),
        "max_gross_exposure": float(config.max_gross_exposure),
        "max_drawdown_halt": float(config.max_drawdown_halt),
        "stop_loss": float(config.stop_loss),
        "source": str(path),
        "source_exists": path.is_file(),
    }


def _rule_payload(rule) -> dict:
    return {
        "id": rule.id,
        "name": rule.name,
        "version": rule.version,
        "condition": rule.condition,
        "severity": rule.severity,
        "action": rule.action,
        "params": rule.params,
    }


def _business_db() -> str | None:
    return os.environ.get("QUANT_BUSINESS_DB") or None


@router.get("/config")
def get_risk_config():
    path = _config_path()
    return _config_payload(load_config(path), path)


@router.put("/config")
def put_risk_config(body: RiskConfigPatch):
    path = _config_path()
    current = load_config(path)
    patch = body.model_dump(exclude_none=True)
    updated = RiskConfig(
        max_single_position=patch.get("max_single_position",
                                      current.max_single_position),
        max_gross_exposure=patch.get("max_gross_exposure",
                                     current.max_gross_exposure),
        max_drawdown_halt=patch.get("max_drawdown_halt",
                                    current.max_drawdown_halt),
        stop_loss=patch.get("stop_loss", current.stop_loss),
        enabled=patch.get("enabled", current.enabled),
    )
    save_config(updated, path)
    return _config_payload(updated, path)


def _load_portfolio(account_id: str):
    """从业务库读账户，构造近似组合；未知账户 404。"""
    from paper.ledger import Ledger, LedgerError
    from paper.store import connect

    conn = connect(_business_db())
    try:
        ledger = Ledger(conn)
        try:
            ledger.cash(account_id)
        except LedgerError:
            raise HTTPException(404, f"unknown account: {account_id}")
        return portfolio_from_ledger(ledger, account_id, pending=[])
    finally:
        conn.close()


@router.get("/status")
def risk_status(account_id: str | None = Query(None, description="账户 id，可空")):
    path = _config_path()
    config = load_config(path)
    payload = {
        "enabled": bool(config.enabled),
        "mode": _MODE[bool(config.enabled)],
        "source": str(path),
        "source_exists": path.is_file(),
        "config": {
            "max_single_position": float(config.max_single_position),
            "max_gross_exposure": float(config.max_gross_exposure),
            "max_drawdown_halt": float(config.max_drawdown_halt),
            "stop_loss": float(config.stop_loss),
        },
        "rules": [_rule_payload(r) for r in RULES],
    }
    if account_id:
        pf = _load_portfolio(account_id)
        decisions = check_portfolio(pf, None, config)
        payload["account"] = {
            "account_id": account_id,
            "equity": round(float(pf.equity()), 2),
            "gross_exposure": round(float(pf.gross_exposure()), 2),
            "decisions": [
                {
                    "allowed": bool(d.allowed),
                    "rule_id": d.rule_id,
                    "reason": d.reason,
                    "severity": d.severity,
                    "checks": d.checks,
                }
                for d in decisions
            ],
        }
    return payload
