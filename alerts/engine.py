"""预警引擎：按交易日批量评估规则，产出预警实例，可选落库。

用法（CLI 见 ``python -m alerts.runner``）::

    ds = Dataset.from_sqlite("quant.db")
    result = run_day(ds, "2026-12-04", rule_ids=["high_position_zhaban"])
    store.save_day(ds, "2026-12-04", result, db_path="data/alerts.sqlite")
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from alerts.base import DISCLAIMER, Alert, Rule
from alerts.context import Dataset, MarketContext
from alerts.rules import all_rules, get

SCHEMA = Path(__file__).resolve().parent / "schema.sql"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class DayResult:
    """单日评估结果。"""

    trade_date: str
    alerts: list[Alert] = field(default_factory=list)
    rule_params: dict[str, dict[str, Any]] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)

    def by_rule(self) -> dict[str, list[Alert]]:
        out: dict[str, list[Alert]] = {}
        for a in self.alerts:
            out.setdefault(a.rule_id, []).append(a)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "trade_date": self.trade_date,
            "count": len(self.alerts),
            "counts_by_rule": {k: len(v) for k, v in self.by_rule().items()},
            "errors": self.errors,
            "alerts": [a.to_dict() for a in self.alerts],
        }


def select_rules(rule_ids: Iterable[str] | None = None) -> list[Rule]:
    if rule_ids is None:
        return list(all_rules().values())
    return [get(rid) for rid in rule_ids]


def run_day(
    dataset: Dataset,
    trade_date: str,
    rule_ids: Iterable[str] | None = None,
    overrides: dict[str, dict[str, Any]] | None = None,
    rules: Iterable[Rule] | None = None,
) -> DayResult:
    """对单个交易日批量评估。as_of = trade_date，规则不得访问其后数据。"""
    ctx = MarketContext(dataset, trade_date)
    if not ctx.is_trading_day(trade_date):
        return DayResult(trade_date=trade_date, errors={"*": f"{trade_date} 不是交易日/无数据"})
    result = DayResult(trade_date=trade_date)
    for rule in (list(rules) if rules is not None else select_rules(rule_ids)):
        rid = rule.spec.id
        try:
            params = rule.resolve_params((overrides or {}).get(rid))
            result.rule_params[rid] = params
            result.alerts.extend(rule.evaluate(ctx, trade_date, params))
        except Exception as exc:  # 单条规则失败不影响其它规则，错误随结果返回
            result.errors[rid] = f"{type(exc).__name__}: {exc}"
    result.alerts.sort(key=lambda a: (a.rule_id, a.symbol, a.evidence_key))
    return result


def run_range(
    dataset: Dataset,
    start: str,
    end: str,
    rule_ids: Iterable[str] | None = None,
    overrides: dict[str, dict[str, Any]] | None = None,
) -> list[DayResult]:
    """对 [start, end] 内每个交易日批量评估（回放用）。"""
    rules = select_rules(rule_ids)
    days = [d for d in dataset.calendar if start <= d <= end]
    out: list[DayResult] = []
    for d in days:
        ctx = MarketContext(dataset, d)
        res = DayResult(trade_date=d)
        for rule in rules:
            rid = rule.spec.id
            try:
                params = rule.resolve_params((overrides or {}).get(rid))
                res.rule_params[rid] = params
                res.alerts.extend(rule.evaluate(ctx, d, params))
            except Exception as exc:
                res.errors[rid] = f"{type(exc).__name__}: {exc}"
        res.alerts.sort(key=lambda a: (a.rule_id, a.symbol, a.evidence_key))
        out.append(res)
    return out


class AlertStore:
    """预警落库（SQLite）；按唯一键 upsert，保证同一天重跑幂等。"""

    def __init__(self, db_path: str | Path) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.executescript(SCHEMA.read_text(encoding="utf-8"))
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "AlertStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def upsert_rules(self, rules: Iterable[Rule], params: dict[str, dict[str, Any]]) -> None:
        now = _now()
        rows = []
        for rule in rules:
            s = rule.spec
            rows.append(
                (
                    s.id,
                    s.version,
                    s.name,
                    s.severity,
                    s.scope,
                    s.status,
                    json.dumps(params.get(s.id, {}), ensure_ascii=False, sort_keys=True),
                    s.condition,
                    s.as_of_rule,
                    now,
                )
            )
        with self.conn:
            self.conn.executemany(
                "INSERT INTO alert_rule (rule_id, rule_version, name, severity, scope, status,"
                " params_json, condition, as_of_rule, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(rule_id, rule_version) DO UPDATE SET"
                " name=excluded.name, severity=excluded.severity, scope=excluded.scope,"
                " status=excluded.status, params_json=excluded.params_json,"
                " condition=excluded.condition, as_of_rule=excluded.as_of_rule",
                rows,
            )

    def save_day(self, result: DayResult, rules: Iterable[Rule] | None = None) -> int:
        """写入单日结果；返回落库行数。重跑同一天结果一致（upsert + 删除消失项）。"""
        rules = list(rules) if rules is not None else select_rules()
        self.upsert_rules(rules, result.rule_params)
        now = _now()
        rows = [
            (
                _alert_id(a),
                a.rule_id,
                a.rule_version,
                a.trade_date,
                a.symbol,
                a.severity,
                a.evidence_key,
                a.reason,
                json.dumps(a.evidence, ensure_ascii=False, sort_keys=True),
                json.dumps(
                    result.rule_params.get(a.rule_id, {}), ensure_ascii=False, sort_keys=True
                ),
                DISCLAIMER,
                now,
                now,
            )
            for a in result.alerts
        ]
        rule_ids = sorted({r.spec.id for r in rules})
        placeholders = ",".join("?" for _ in rule_ids)
        with self.conn:
            # 先删当日这些规则的旧结果，再插入：规则参数变化导致某些预警消失时也能保持一致。
            self.conn.execute(
                f"DELETE FROM alert WHERE trade_date=? AND rule_id IN ({placeholders})",
                (result.trade_date, *rule_ids),
            )
            self.conn.executemany(
                "INSERT INTO alert (alert_id, rule_id, rule_version, trade_date, symbol,"
                " severity, evidence_key, reason, evidence_json, params_json, disclaimer,"
                " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(rule_id, trade_date, symbol, evidence_key) DO UPDATE SET"
                " alert_id=excluded.alert_id, rule_version=excluded.rule_version,"
                " severity=excluded.severity, reason=excluded.reason,"
                " evidence_json=excluded.evidence_json, params_json=excluded.params_json,"
                " updated_at=excluded.updated_at",
                rows,
            )
        return len(rows)

    def query(
        self,
        trade_date: str | None = None,
        start: str | None = None,
        end: str | None = None,
        rule_id: str | None = None,
        symbol: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        sql = (
            "SELECT alert_id, rule_id, rule_version, trade_date, symbol, severity,"
            " evidence_key, reason, evidence_json, params_json, disclaimer"
            " FROM alert WHERE 1=1"
        )
        args: list[Any] = []
        if trade_date:
            sql += " AND trade_date = ?"
            args.append(trade_date)
        if start:
            sql += " AND trade_date >= ?"
            args.append(start)
        if end:
            sql += " AND trade_date <= ?"
            args.append(end)
        if rule_id:
            sql += " AND rule_id = ?"
            args.append(rule_id)
        if symbol:
            sql += " AND symbol = ?"
            args.append(symbol)
        sql += " ORDER BY trade_date DESC, rule_id, symbol"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(int(limit))
        cur = self.conn.execute(sql, args)
        cols = [c[0] for c in cur.description]
        out = []
        for row in cur.fetchall():
            item = dict(zip(cols, row))
            item["evidence"] = json.loads(item.pop("evidence_json"))
            item["params"] = json.loads(item.pop("params_json"))
            out.append(item)
        return out


def _alert_id(a: Alert) -> str:
    """稳定 id：同 (rule, date, symbol, key) 重跑生成同一个 id。"""
    key = f"{a.rule_id}|{a.trade_date}|{a.symbol}|{a.evidence_key}"
    return str(uuid.uuid5(uuid.NAMESPACE_URL, key))
