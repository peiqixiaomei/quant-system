"""退市股票缺失（幸存者偏差）。

只读库内已有元数据，不联网、不 import baostock（安全红线）。

数据源优先级：
1. ``--delisted-db`` + ``--delisted-table`` 指定的只读 SQLite 表，需含
   ``code``（或 ``symbol``）与 ``outDate``/``out_date`` 列；
2. canonical 库自身若有 ``stock_basic`` 且含 outDate 列。

两者都拿不到时输出一条 INFO：「待回填完成后可查」，并把已知事实写进报告：
Baostock ``query_stock_basic`` 能返回已退市股票（outDate 非空），sh.600001 退市
2009-12-29、sz.000003 退市 2002-06-14；当前缺口属**股票池口径**问题，不是数据源
障碍（退市股日线可以取到）。

命中清单时：统计「已退市股票中未在 stock_daily 出现的只数」，列出样本。
回填未完成前降级 INFO，但数字必须明确报出。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .base import CheckResult, Context, Finding, partial_severity, table_exists

KNOWN_FACTS = (
    "Baostock query_stock_basic 可返回已退市股票（outDate 非空）："
    "sh.600001 退市 2009-12-29、sz.000003 退市 2002-06-14。"
    "退市前存在 tradestatus=0 / volume=0 的停牌行。"
    "当前缺口属股票池口径问题，非数据源障碍。"
)

DATE_COLS = ("outDate", "out_date", "delist_date", "delisting_date")


def _normalize(raw: str) -> str | None:
    """把 sh.600001 / sh600001 / 600001 / 600001.SH 统一为 600001.SH。"""
    from data.collectors.schema import normalize_code
    return normalize_code(raw)


def _load_from_sqlite(db: str, table: str) -> list[dict] | None:
    path = Path(db)
    if not path.exists():
        return None
    con = None
    try:
        con = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        cols = {r[1] for r in con.execute(f'PRAGMA table_info("{table}")')}
        if not cols:
            return None
        code_col = "code" if "code" in cols else ("symbol" if "symbol" in cols else None)
        date_col = next((c for c in DATE_COLS if c in cols), None)
        if not code_col or not date_col:
            return None
        rows = con.execute(
            f'SELECT "{code_col}" AS code, "{date_col}" AS out_date '
            f'FROM "{table}" WHERE "{date_col}" IS NOT NULL '
            f'AND TRIM(CAST("{date_col}" AS TEXT)) <> \'\''
        ).fetchall()
        out = []
        for r in rows:
            norm = _normalize(r["code"])
            if norm:
                out.append({"code": norm, "raw": r["code"], "out_date": str(r["out_date"])[:10]})
        return out
    except sqlite3.Error:
        return None
    finally:
        try:
            con.close()
        except Exception:  # noqa: BLE001
            pass


def _load_delisted(con, ctx: Context) -> tuple[list[dict] | None, str | None]:
    if ctx.delisted_db and ctx.delisted_table:
        rows = _load_from_sqlite(ctx.delisted_db, ctx.delisted_table)
        if rows is not None:
            return rows, f"{ctx.delisted_db}:{ctx.delisted_table}"
    if table_exists(con, "stock_basic"):
        cols = {r[1] for r in con.execute("PRAGMA table_info(stock_basic)")}
        date_col = next((c for c in DATE_COLS if c in cols), None)
        if date_col and "code" in cols:
            rows = [dict(r) for r in con.execute(
                f"SELECT code, {date_col} AS out_date FROM stock_basic "
                f"WHERE {date_col} IS NOT NULL AND TRIM(CAST({date_col} AS TEXT)) <> ''"
            )]
            return rows, "stock_basic"
    return None, None


def run(con, ctx: Context) -> CheckResult:
    res = CheckResult(id="delisted_coverage", title="退市股票缺失（幸存者偏差）")
    if not table_exists(con, "stock_daily"):
        res.skipped = "stock_daily 不存在"
        return res

    delisted, source = _load_delisted(con, ctx)
    covered_codes = {r[0] for r in con.execute("SELECT DISTINCT code FROM stock_daily")}

    if delisted is None:
        res.metrics = {"delisted_source": None, "delisted_list_available": False,
                       "delisted_uncovered": None}
        res.notes.append(
            "未找到含 outDate 的退市清单（库内无 stock_basic，也未指定 --delisted-db）"
        )
        res.add(Finding(
            check_id=res.id, kind="delisted_list_unavailable", severity="INFO",
            entity="stock_daily",
            message="退市股票清单当前不可得：待回填完成后可查（需股票池口径修复，非数据源障碍）",
            impact={"delisted_uncovered": None},
            samples=[],
            note=KNOWN_FACTS,
        ))
        return res

    seen = set()
    uniq = []
    for r in delisted:
        if r["code"] not in seen:
            seen.add(r["code"])
            uniq.append(r)
    uncovered = [r for r in uniq if r["code"] not in covered_codes]

    res.metrics = {
        "delisted_source": source,
        "delisted_list_available": True,
        "delisted_total": len(uniq),
        "delisted_covered": len(uniq) - len(uncovered),
        "delisted_uncovered": len(uncovered),
    }
    if uncovered:
        sev = partial_severity(ctx, "WARN")
        res.add(Finding(
            check_id=res.id, kind="delisted_uncovered", severity=sev,
            entity="stock_daily",
            message=(f"已退市股票 {len(uniq)} 只中有 {len(uncovered)} 只未在 stock_daily 覆盖"
                     + ("（回填未完成，降级 INFO）" if sev == "INFO" else "")),
            impact={"delisted_total": len(uniq), "delisted_uncovered": len(uncovered),
                    "codes": len(uncovered)},
            samples=uncovered[: ctx.samples],
            note=KNOWN_FACTS,
        ))
    else:
        res.notes.append(f"退市清单 {len(uniq)} 只，stock_daily 全部覆盖")
    return res
