"""交易日历完整性：缺失交易日、非交易日有数据。

巡检不联网、不 import baostock（安全红线），因此没有权威交易所日历。用库内其它
行情表（limit_up_pool / fund_flow / sector_daily）的日期并集作为**参照日历**：

- 参照日历里存在、但 stock_daily 没有的日期 → 缺失交易日（覆盖率问题，回填未完成
  时一律 INFO）
- stock_daily 里落在周六/周日的日期 → 非交易日有数据（真实错误，ERROR；A 股周末
  从不交易）
- 参照表存在、但 stock_daily 在其首尾区间外 → 不判缺失（回填区间不同）

若库内没有任何参照表，本检查 skipped，并说明需要外部日历。
"""
from __future__ import annotations

from .base import CheckResult, Context, Finding, partial_severity, table_exists

REFERENCE_TABLES = ("limit_up_pool", "fund_flow", "sector_daily")


def _distinct_dates(con, table: str, ctx: Context) -> set[str]:
    where, args = ctx.where()
    return {r[0] for r in con.execute(
        f"SELECT DISTINCT trade_date FROM {table}{where}", args)}


def run(con, ctx: Context) -> CheckResult:
    res = CheckResult(id="trade_calendar", title="交易日历完整性")
    if not table_exists(con, "stock_daily"):
        res.skipped = "stock_daily 不存在"
        return res
    refs = [t for t in REFERENCE_TABLES if table_exists(con, t)]
    if not refs:
        res.skipped = "库内无参照行情表，无法在离线条件下判定交易日历"
        return res

    have = _distinct_dates(con, "stock_daily", ctx)
    ref: set[str] = set()
    for t in refs:
        ref |= _distinct_dates(con, t, ctx)
    if not ref:
        res.skipped = "参照表在范围内无数据"
        return res

    lo, hi = min(ref), max(ref)
    missing = sorted(d for d in ref - have if lo <= d <= hi)

    where, args = ctx.where()
    weekend = [dict(r) for r in con.execute(
        f"SELECT trade_date, COUNT(*) AS rows FROM stock_daily{where}"
        f"{' AND ' if where else ' WHERE '}strftime('%w', trade_date) IN ('0','6') "
        f"GROUP BY trade_date ORDER BY trade_date", args)]

    res.metrics = {"reference_days": len(ref), "stock_daily_days": len(have),
                   "missing_days": len(missing), "weekend_days": len(weekend),
                   "reference_tables": refs}
    if missing:
        sev = partial_severity(ctx, "WARN")
        res.add(Finding(
            check_id=res.id, kind="missing_trading_day", severity=sev,
            entity="stock_daily",
            message=(f"{len(missing)} 个参照交易日缺 stock_daily 数据"
                     + ("（回填未完成，降级 INFO）" if sev == "INFO" else "")),
            impact={"days": len(missing)},
            samples=[{"trade_date": d} for d in missing[: ctx.samples]],
            note="参照日历取自库内 limit_up_pool/fund_flow/sector_daily 的日期并集",
        ))
    if weekend:
        res.add(Finding(
            check_id=res.id, kind="weekend_data", severity="ERROR",
            entity="stock_daily",
            message=f"{len(weekend)} 个周末日期存在 stock_daily 数据（非交易日不应有行情）",
            impact={"days": len(weekend), "rows": sum(w["rows"] for w in weekend)},
            samples=weekend[: ctx.samples],
        ))
    if not res.findings:
        res.notes.append(
            f"参照 {len(ref)} 个交易日，stock_daily 覆盖 {len(have)} 个，无缺失、无周末数据")
    return res
