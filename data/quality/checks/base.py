"""巡检检查的公共骨架：分级、结果结构、只读连接与通用 SQL 工具。

设计约束（任务规格）：
- 每个检查独立函数 ``run(con, ctx) -> CheckResult``，可单独调用、单独测试；
- 只读 canonical 库，连接一律 ``file:...?mode=ro``；
- 不 import baostock / 不发起任何网络请求；
- 覆盖率类检查在回填未完成时降级为 INFO。
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

SEVERITY_ORDER = {"INFO": 0, "WARN": 1, "ERROR": 2}


@dataclass
class Finding:
    """一条问题。没有样本等于没报，所以 samples 必须非空。"""

    check_id: str
    kind: str
    severity: str
    message: str
    entity: str = "global"
    impact: dict = field(default_factory=dict)
    samples: list[dict] = field(default_factory=list)
    note: str | None = None

    @property
    def fingerprint(self) -> str:
        return f"{self.check_id}|{self.kind}|{self.entity}"

    def as_dict(self) -> dict:
        return {
            "check_id": self.check_id,
            "kind": self.kind,
            "severity": self.severity,
            "entity": self.entity,
            "fingerprint": self.fingerprint,
            "message": self.message,
            "impact": self.impact,
            "samples": self.samples,
            "note": self.note,
        }


@dataclass
class CheckResult:
    id: str
    title: str
    findings: list[Finding] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    skipped: str | None = None  # 非 None 表示未执行（表/列不存在等）

    @property
    def severity(self) -> str:
        if not self.findings:
            return "INFO"
        return max((f.severity for f in self.findings), key=SEVERITY_ORDER.__getitem__)

    @property
    def status(self) -> str:
        if self.skipped:
            return "skipped"
        return self.severity.lower() if self.findings else "ok"

    def add(self, finding: Finding) -> None:
        self.findings.append(finding)

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status,
            "severity": self.severity,
            "skipped": self.skipped,
            "metrics": self.metrics,
            "notes": self.notes,
            "findings": [f.as_dict() for f in self.findings],
        }


@dataclass
class Context:
    """巡检范围与运行参数。partial=True 时覆盖率类问题降级 INFO。"""

    start: str | None = None
    end: str | None = None
    samples: int = 10
    partial: bool = True
    # 可选的已退市清单来源（只读 SQLite，表内需有 outDate/out_date 列）
    delisted_db: str | None = None
    delisted_table: str | None = None
    # 可选的退市整理期区间清单（本地 JSON/CSV：code,start_date,end_date），只读本地文件
    delist_period_file: str | None = None
    # 旧库（只读）：迁移无损交叉验证用，默认 D:/codefile/.../app-market.db:st_limit_stock
    legacy_db: str | None = None
    legacy_table: str | None = None
    # 旧库日线表（source_row_fidelity 用），默认 st_stock_daily
    legacy_table_stock_daily: str | None = None

    def where(self, date_col: str = "trade_date") -> tuple[str, tuple]:
        clauses, args = [], []
        if self.start:
            clauses.append(f"{date_col} >= ?")
            args.append(self.start)
        if self.end:
            clauses.append(f"{date_col} <= ?")
            args.append(self.end)
        return (" WHERE " + " AND ".join(clauses), tuple(args)) if clauses else ("", ())


def connect_ro(db: str | Path) -> sqlite3.Connection:
    """只读连接。Windows 路径需转 as_posix 才能放进 URI。"""
    path = Path(db)
    if not path.exists():
        raise FileNotFoundError(f"数据库不存在: {path}")
    con = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def table_columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in con.execute(f'PRAGMA table_info("{table}")')}


def table_exists(con: sqlite3.Connection, table: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def has_column(con: sqlite3.Connection, table: str, column: str) -> bool:
    return table_exists(con, table) and column in table_columns(con, table)


def rows_to_dicts(rows) -> list[dict]:
    return [dict(r) for r in rows]


def numeric_expr(col: str) -> str:
    """数值列的可用性判定：空串与 NULL 都视为缺失（任务规格第 3 条）。"""
    return f"typeof({col}) IN ('real','integer')"


# 停牌行判定：canonical 库不落停牌行，但半成品/增量库可能有
# tradestatus=0、volume=0 或空串。价格类检查一律先排除。
SUSPENDED_SQL = "(volume IS NULL OR TRIM(CAST(volume AS TEXT)) = '' OR volume <= 0)"


def not_suspended_sql(alias: str = "") -> str:
    p = f"{alias}." if alias else ""
    return (
        f"({p}volume IS NOT NULL AND TRIM(CAST({p}volume AS TEXT)) <> '' "
        f"AND {p}volume > 0)"
    )


def partial_severity(ctx: Context, severity: str) -> str:
    """覆盖率类问题在回填未完成时降级 INFO。一致性错误不受影响。"""
    return "INFO" if ctx.partial and severity == "WARN" else severity
