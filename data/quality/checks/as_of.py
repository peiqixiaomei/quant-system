"""as_of 覆盖率 与 as_of 早于 trade_date 的时点错误。

- as_of 缺失 / 空串 → ERROR（契约要求每表必须有 as_of，用于防未来函数）
- as_of 早于 trade_date → ERROR（时点倒挂，回测会用到未来信息）
- as_of 恰为 trade_date 当天但早于 15:00 收盘 → WARN（当日收盘前不可得）
- as_of 距 trade_date 超过 30 天 → WARN（可能是补数写入，需确认是否可回测）

按表检查：stock_daily / sector_daily / fund_flow / lhb_seat / limit_up_pool。
"""
from __future__ import annotations

from .base import CheckResult, Context, Finding, table_exists

TABLES = ("stock_daily", "sector_daily", "fund_flow", "lhb_seat", "limit_up_pool")


def _check_table(con, table: str, ctx: Context, res: CheckResult) -> None:
    where, args = ctx.where()
    extra = " AND " if where else " WHERE "
    total = con.execute(f"SELECT COUNT(*) FROM {table}{where}", args).fetchone()[0]
    if total == 0:
        res.notes.append(f"{table}: 范围内无数据")
        return
    missing = con.execute(
        f"SELECT code_or_key AS entity, trade_date, as_of FROM ("
        f"  SELECT {'code' if table != 'sector_daily' else 'sector_code'} AS code_or_key,"
        f" trade_date, as_of FROM {table}{where}{extra}"
        f"(as_of IS NULL OR TRIM(CAST(as_of AS TEXT)) = '')) LIMIT ?",
        (*args, ctx.samples),
    ).fetchall()
    n_missing = con.execute(
        f"SELECT COUNT(*) FROM {table}{where}{extra}"
        f"(as_of IS NULL OR TRIM(CAST(as_of AS TEXT)) = '')", args).fetchone()[0]
    inverted = con.execute(
        f"SELECT {'code' if table != 'sector_daily' else 'sector_code'} AS entity,"
        f" trade_date, as_of FROM {table}{where}{extra}"
        f"as_of IS NOT NULL AND TRIM(CAST(as_of AS TEXT)) <> '' "
        f"AND date(as_of) < trade_date ORDER BY trade_date LIMIT ?",
        (*args, ctx.samples),
    ).fetchall()
    n_inverted = con.execute(
        f"SELECT COUNT(*) FROM {table}{where}{extra}"
        f"as_of IS NOT NULL AND TRIM(CAST(as_of AS TEXT)) <> '' "
        f"AND date(as_of) < trade_date", args).fetchone()[0]
    preclose = con.execute(
        f"SELECT {'code' if table != 'sector_daily' else 'sector_code'} AS entity,"
        f" trade_date, as_of FROM {table}{where}{extra}"
        f"as_of IS NOT NULL AND date(as_of) = trade_date "
        f"AND time(as_of) < '15:00:00' ORDER BY trade_date LIMIT ?",
        (*args, ctx.samples),
    ).fetchall()
    n_preclose = con.execute(
        f"SELECT COUNT(*) FROM {table}{where}{extra}"
        f"as_of IS NOT NULL AND date(as_of) = trade_date AND time(as_of) < '15:00:00'",
        args).fetchone()[0]
    stale = con.execute(
        f"SELECT {'code' if table != 'sector_daily' else 'sector_code'} AS entity,"
        f" trade_date, as_of FROM {table}{where}{extra}"
        f"as_of IS NOT NULL AND julianday(date(as_of)) - julianday(trade_date) > 30 "
        f"ORDER BY trade_date LIMIT ?", (*args, ctx.samples)).fetchall()
    n_stale = con.execute(
        f"SELECT COUNT(*) FROM {table}{where}{extra}"
        f"as_of IS NOT NULL AND julianday(date(as_of)) - julianday(trade_date) > 30",
        args).fetchone()[0]

    res.metrics[table] = {
        "rows": total,
        "as_of_coverage": round(1 - n_missing / total, 6),
        "missing": n_missing, "before_trade_date": n_inverted,
        "before_close": n_preclose, "stale_over_30d": n_stale,
    }
    if n_missing:
        res.add(Finding(
            check_id=res.id, kind="as_of_missing", severity="ERROR", entity=table,
            message=f"{table}: {n_missing} 行 as_of 缺失/空串（覆盖率 {1 - n_missing/total:.2%}）",
            impact={"rows": n_missing, "table": table},
            samples=[dict(r) for r in missing],
        ))
    if n_inverted:
        res.add(Finding(
            check_id=res.id, kind="as_of_before_trade_date", severity="ERROR", entity=table,
            message=f"{table}: {n_inverted} 行 as_of 早于 trade_date（时点倒挂，回测会用未来信息）",
            impact={"rows": n_inverted, "table": table},
            samples=[dict(r) for r in inverted],
        ))
    if n_preclose:
        res.add(Finding(
            check_id=res.id, kind="as_of_before_close", severity="WARN", entity=table,
            message=f"{table}: {n_preclose} 行 as_of 在当日 15:00 收盘前",
            impact={"rows": n_preclose, "table": table},
            samples=[dict(r) for r in preclose],
        ))
    if n_stale:
        res.add(Finding(
            check_id=res.id, kind="as_of_stale", severity="WARN", entity=table,
            message=f"{table}: {n_stale} 行 as_of 距 trade_date 超过 30 天（补数写入？）",
            impact={"rows": n_stale, "table": table},
            samples=[dict(r) for r in stale],
        ))


def run(con, ctx: Context) -> CheckResult:
    res = CheckResult(id="as_of", title="as_of 覆盖率与时点正确性")
    tables = [t for t in TABLES if table_exists(con, t)]
    if not tables:
        res.skipped = "范围内无契约表"
        return res
    for t in tables:
        _check_table(con, t, ctx, res)
    if not res.findings:
        res.notes.append("所有表 as_of 覆盖率 100%，无时点倒挂")
    return res
