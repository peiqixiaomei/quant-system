"""is_st 逐日列：全 NULL 股票、按日覆盖不全、取值域异常、与 stock_meta 最新状态矛盾。

契约 v0.3 新增列，回填期间部分行可能为 NULL，因此覆盖类问题降级 INFO；
取值域错误（非 0/1）与「最新一日与 stock_meta.is_st 矛盾」属于一致性错误，保持 WARN。
"""
from __future__ import annotations

from .base import CheckResult, Context, Finding, partial_severity, table_exists


def run(con, ctx: Context) -> CheckResult:
    res = CheckResult(id="is_st", title="is_st 逐日标记完整性")
    if not table_exists(con, "stock_daily"):
        res.skipped = "stock_daily 不存在"
        return res
    cols = {r[1] for r in con.execute("PRAGMA table_info(stock_daily)")}
    if "is_st" not in cols:
        res.skipped = "stock_daily 无 is_st 列（契约 v0.3 未落地）"
        return res

    where, args = ctx.where()
    extra = " AND " if where else " WHERE "

    total, filled = con.execute(
        f"SELECT COUNT(*), COUNT(is_st) FROM stock_daily{where}", args).fetchone()
    all_null_codes = con.execute(
        f"SELECT code, COUNT(*) AS rows, MIN(trade_date) AS first_date, "
        f"MAX(trade_date) AS last_date FROM stock_daily{where}"
        f"{' AND ' if where else ' WHERE '}1=1 "
        f"GROUP BY code HAVING COUNT(is_st) = 0 ORDER BY rows DESC", args).fetchall()
    partial_codes = con.execute(
        f"SELECT code, COUNT(*) AS rows, COUNT(is_st) AS filled, "
        f"ROUND(COUNT(is_st)*1.0/COUNT(*), 4) AS fill_rate "
        f"FROM stock_daily{where}{' AND ' if where else ' WHERE '}1=1 "
        f"GROUP BY code HAVING COUNT(is_st) > 0 AND COUNT(is_st) < COUNT(*) "
        f"ORDER BY rows - filled DESC LIMIT ?", (*args, ctx.samples)).fetchall()
    n_partial_codes = con.execute(
        f"SELECT COUNT(*) FROM (SELECT code FROM stock_daily{where}"
        f"{' AND ' if where else ' WHERE '}1=1 GROUP BY code "
        f"HAVING COUNT(is_st) > 0 AND COUNT(is_st) < COUNT(*))", args).fetchone()[0]
    partial_dates = con.execute(
        f"SELECT trade_date, COUNT(*) AS rows, COUNT(is_st) AS filled "
        f"FROM stock_daily{where}{' AND ' if where else ' WHERE '}1=1 "
        f"GROUP BY trade_date HAVING COUNT(is_st) < COUNT(*) "
        f"ORDER BY trade_date LIMIT ?", (*args, ctx.samples)).fetchall()
    n_partial_dates = con.execute(
        f"SELECT COUNT(*) FROM (SELECT trade_date FROM stock_daily{where}"
        f"{' AND ' if where else ' WHERE '}1=1 GROUP BY trade_date "
        f"HAVING COUNT(is_st) < COUNT(*))", args).fetchone()[0]
    bad_domain = con.execute(
        f"SELECT code, trade_date, is_st FROM stock_daily{where}{extra}"
        f"is_st IS NOT NULL AND is_st NOT IN (0, 1) ORDER BY trade_date, code", args
    ).fetchall()

    meta_mismatch = []
    if table_exists(con, "stock_meta"):
        meta_mismatch = con.execute(
            f"SELECT d.code, d.is_st AS daily_is_st, m.is_st AS meta_is_st, d.trade_date "
            f"FROM (SELECT code, is_st, trade_date FROM stock_daily{where}"
            f"{' AND ' if where else ' WHERE '}"
            f"trade_date = (SELECT MAX(trade_date) FROM stock_daily{where})) d "
            f"JOIN stock_meta m ON m.code = d.code "
            f"WHERE d.is_st IS NOT NULL AND m.is_st IS NOT NULL "
            f"AND d.is_st <> m.is_st ORDER BY d.code", args + args).fetchall()

    res.metrics = {
        "rows": total, "rows_filled": filled,
        "fill_rate": round(filled / total, 6) if total else 0.0,
        "codes_all_null": len(all_null_codes),
        "codes_partial": n_partial_codes,
        "dates_partial": n_partial_dates,
        "bad_domain_rows": len(bad_domain),
        "latest_vs_meta_mismatch": len(meta_mismatch),
    }
    sev = partial_severity(ctx, "WARN")
    if all_null_codes:
        res.add(Finding(
            check_id=res.id, kind="is_st_all_null_codes", severity=sev,
            entity="stock_daily",
            message=(f"{len(all_null_codes)} 只股票 is_st 全为 NULL"
                     + ("（回填未完成，降级 INFO）" if sev == "INFO" else "")),
            impact={"codes": len(all_null_codes),
                    "rows": sum(r["rows"] for r in all_null_codes)},
            samples=[dict(r) for r in all_null_codes[: ctx.samples]],
        ))
    if n_partial_codes or n_partial_dates:
        res.add(Finding(
            check_id=res.id, kind="is_st_partial_coverage", severity=sev,
            entity="stock_daily",
            message=(f"is_st 覆盖不全：{n_partial_codes} 只股票、"
                     f"{n_partial_dates} 个交易日存在 NULL"
                     + ("（回填未完成，降级 INFO）" if sev == "INFO" else "")),
            impact={"codes": n_partial_codes, "days": n_partial_dates},
            samples=([{"scope": "code", **dict(r)} for r in partial_codes]
                     + [{"scope": "date", **dict(r)} for r in partial_dates])[: ctx.samples],
        ))
    if bad_domain:
        res.add(Finding(
            check_id=res.id, kind="is_st_bad_domain", severity="ERROR",
            entity="stock_daily",
            message=f"{len(bad_domain)} 行 is_st 取值不在 {{0,1}}",
            impact={"rows": len(bad_domain), "codes": len({r["code"] for r in bad_domain})},
            samples=[dict(r) for r in bad_domain[: ctx.samples]],
        ))
    if meta_mismatch:
        res.add(Finding(
            check_id=res.id, kind="is_st_latest_vs_meta", severity="WARN",
            entity="stock_meta",
            message=(f"{len(meta_mismatch)} 只股票最新交易日的 is_st 与 stock_meta 最新状态矛盾"
                     "（v0.3 后 stock_meta 应降级为最新状态辅助字段）"),
            impact={"codes": len(meta_mismatch)},
            samples=[dict(r) for r in meta_mismatch[: ctx.samples]],
        ))
    if not res.findings:
        res.notes.append(f"is_st 覆盖 {filled}/{total} 行，无全 NULL 股票、无取值域错误")
    return res
