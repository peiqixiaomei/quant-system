"""质量报告骨架：行数 / 空值率 / 日期范围 / 重复主键 / as_of 完整性。

产物：JSON（机器可读）+ 人读 Markdown 摘要。

用法::

    from data.quality.report import build_report, render_markdown, save_report
    report = build_report(con, ["stock_daily"], trade_date="2026-12-04")
    save_report(report, out_dir="data/quality/reports")
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from data.collectors import schema
from data.pipeline.landing import CONTRACT_TABLES, ContractTableMissing

# 关键字段：空值率超过阈值需要人工看
KEY_COLUMNS: dict[str, list[str]] = {
    "stock_daily": ["code", "trade_date", "close", "pre_close", "volume", "pct_chg", "as_of"],
    "sector_daily": ["sector_code", "trade_date", "pct_chg", "as_of"],
    "fund_flow": ["code", "trade_date", "main_net_inflow", "as_of"],
    "lhb_seat": ["code", "trade_date", "seat_name", "as_of"],
    "limit_up_pool": ["code", "trade_date", "limit_type", "as_of"],
}

DATE_COLUMN = {"stock_fina": "report_date"}


@dataclass
class TableReport:
    table: str
    rows: int
    date_min: str | None
    date_max: str | None
    distinct_dates: int
    null_rates: dict[str, float]
    duplicate_keys: int
    primary_key: list[str]
    as_of_missing: int
    as_of_coverage: float
    checks: dict[str, bool] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "table": self.table,
            "rows": self.rows,
            "date_range": {"min": self.date_min, "max": self.date_max},
            "distinct_dates": self.distinct_dates,
            "null_rates": self.null_rates,
            "duplicate_keys": self.duplicate_keys,
            "primary_key": self.primary_key,
            "as_of": {"missing": self.as_of_missing, "coverage": round(self.as_of_coverage, 4)},
            "checks": self.checks,
            "warnings": self.warnings,
        }


def _date_col(table: str) -> str:
    return DATE_COLUMN.get(table, "trade_date")


def _columns(con: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]


def profile_table(
    con: sqlite3.Connection,
    table: str,
    *,
    trade_date: str | None = None,
) -> TableReport:
    if table not in CONTRACT_TABLES:
        raise ContractTableMissing(f"{table} 不在契约 db-schema.sql 中")
    dcol = _date_col(table)
    where, args = "", ()
    if trade_date:
        where, args = f" WHERE {dcol}=?", (trade_date,)

    rows = con.execute(f"SELECT COUNT(*) FROM {table}{where}", args).fetchone()[0]
    if rows == 0:
        return TableReport(
            table=table, rows=0, date_min=None, date_max=None, distinct_dates=0,
            null_rates={}, duplicate_keys=0, primary_key=list(schema.PRIMARY_KEYS.get(table, ())),
            as_of_missing=0, as_of_coverage=0.0,
            checks={"has_rows": False},
            warnings=["表为空"],
        )

    dmin, dmax, ndates = con.execute(
        f"SELECT MIN({dcol}), MAX({dcol}), COUNT(DISTINCT {dcol}) FROM {table}{where}", args
    ).fetchone()

    cols = _columns(con, table)
    null_rates: dict[str, float] = {}
    for col in cols:
        n_null = con.execute(
            f'SELECT COUNT(*) FROM {table}{where} AND "{col}" IS NULL' if where
            else f'SELECT COUNT(*) FROM {table} WHERE "{col}" IS NULL', args
        ).fetchone()[0]
        null_rates[col] = round(n_null / rows, 4)

    pk = schema.PRIMARY_KEYS.get(table, ())
    duplicate_keys = 0
    if pk:
        pk_cols = ",".join(f'"{c}"' for c in pk)
        duplicate_keys = con.execute(
            f"SELECT COALESCE(SUM(n - 1), 0) FROM ("
            f"SELECT COUNT(*) AS n FROM {table}{where} GROUP BY {pk_cols} HAVING n > 1)", args
        ).fetchone()[0]

    as_of_missing = con.execute(
        f"SELECT COUNT(*) FROM {table}{where} AND as_of IS NULL" if where
        else f"SELECT COUNT(*) FROM {table} WHERE as_of IS NULL", args
    ).fetchone()[0]

    report = TableReport(
        table=table, rows=rows, date_min=dmin, date_max=dmax, distinct_dates=ndates,
        null_rates=null_rates, duplicate_keys=duplicate_keys, primary_key=list(pk),
        as_of_missing=as_of_missing, as_of_coverage=1.0 - as_of_missing / rows,
    )

    # ---- 检查项
    report.checks["has_rows"] = rows > 0
    report.checks["as_of_complete"] = as_of_missing == 0
    report.checks["no_duplicate_pk"] = duplicate_keys == 0
    for col in KEY_COLUMNS.get(table, []):
        if col in null_rates:
            report.checks[f"no_null:{col}"] = null_rates[col] == 0.0
            if null_rates[col] > 0 and col in ("code", "trade_date"):
                report.warnings.append(f"主键字段 {col} 存在空值（{null_rates[col]:.2%}）")

    # 契约列全空要显式告警：可能是源缺字段，也可能是采集口径未覆盖
    contract_cols = set(schema.DATASET_COLUMNS.get(table, [])) - {"as_of"}
    for col, rate in null_rates.items():
        if rate == 1.0 and col in contract_cols and col not in ("turnover", "adj_factor"):
            report.warnings.append(f"契约列 {col} 全为空（源未提供）")

    # 业务口径：涨停/跌停必须与 pct_chg 同向；停牌不应有成交
    if table == "stock_daily":
        bad_limit = con.execute(
            f"SELECT COUNT(*) FROM stock_daily{where} AND ("
            "(is_limit_up=1 AND pct_chg<0) OR (is_limit_down=1 AND pct_chg>0))" if where
            else "SELECT COUNT(*) FROM stock_daily WHERE "
            "(is_limit_up=1 AND pct_chg<0) OR (is_limit_down=1 AND pct_chg>0)", args
        ).fetchone()[0]
        report.checks["limit_flag_consistent"] = bad_limit == 0
        if bad_limit:
            report.warnings.append(f"{bad_limit} 行涨跌停标记与涨跌幅方向矛盾")
        zero_vol = con.execute(
            f"SELECT COUNT(*) FROM stock_daily{where} AND volume<=0" if where
            else "SELECT COUNT(*) FROM stock_daily WHERE volume<=0", args
        ).fetchone()[0]
        report.checks["no_zero_volume"] = zero_vol == 0
        if zero_vol:
            report.warnings.append(f"{zero_vol} 行成交量<=0（疑似停牌未剔除）")
    return report


def build_report(
    con: sqlite3.Connection,
    tables: list[str] | None = None,
    *,
    trade_date: str | None = None,
) -> dict:
    tables = tables or ["stock_daily", "sector_daily", "fund_flow", "lhb_seat", "limit_up_pool"]
    reports = [profile_table(con, t, trade_date=trade_date) for t in tables]
    overall_ok = all(all(r.checks.values()) for r in reports if r.rows > 0)
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "trade_date": trade_date,
        "overall_ok": overall_ok,
        "tables": [r.as_dict() for r in reports],
    }


def render_markdown(report: dict) -> str:
    lines = [
        f"# 数据质量报告（{report.get('trade_date') or '全量'}）",
        "",
        f"- 生成时间：{report['generated_at']}",
        f"- 总体结论：{'通过' if report['overall_ok'] else '有告警'}",
        "",
        "| 表 | 行数 | 日期范围 | 交易日数 | 重复主键 | as_of 覆盖 | 关键空值率 | 告警 |",
        "| --- | ---: | --- | ---: | ---: | ---: | --- | --- |",
    ]
    for t in report["tables"]:
        key_nulls = [
            f"{c}={v:.2%}" for c, v in t["null_rates"].items()
            if c in KEY_COLUMNS.get(t["table"], []) and v > 0
        ]
        date_range = f"{t['date_range']['min']} ~ {t['date_range']['max']}" if t["rows"] else "—"
        warnings = "；".join(t["warnings"]) if t["warnings"] else "—"
        lines.append(
            f"| {t['table']} | {t['rows']} | {date_range} | {t['distinct_dates']} | "
            f"{t['duplicate_keys']} | {t['as_of']['coverage']:.2%} | "
            f"{', '.join(key_nulls) or '—'} | {warnings} |"
        )
    lines += [
        "",
        "口径：空值率 = NULL 行 / 总行数；缺失一律保留 NULL，不补 0"
        "（contracts/data-dictionary.md）。",
        "as_of 覆盖 = 1 - as_of 为空的行数 / 总行数，必须 100%。",
    ]
    return "\n".join(lines) + "\n"


def save_report(
    report: dict, out_dir: str | Path = "data/quality/reports", *, stem: str | None = None
) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    name = stem or f"quality_{report.get('trade_date') or 'all'}_{datetime.now():%Y%m%d_%H%M%S}"
    json_path = out / f"{name}.json"
    md_path = out / f"{name}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return {"json": str(json_path), "markdown": str(md_path)}
