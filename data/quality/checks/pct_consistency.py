"""close/pre_close-1 与 pct_chg 一致性（容差内）。

口径：
- 只在非停牌行（volume > 0）上检查；
- pct_chg 为空串/NULL/文本时视为「缺失」，不计为不一致（任务规格第 3 条）；
- 容差默认 0.05 个百分点（源库 pctChg 为 4 位小数，实测最大偏差 5e-5）。
偏差超过容差即 ERROR：说明 pct_chg 与价格列来自不同复权口径，回测会算出假涨跌幅。
"""
from __future__ import annotations

from .base import CheckResult, Context, Finding, not_suspended_sql, table_exists

TOLERANCE_PCT = 0.05


def run(con, ctx: Context) -> CheckResult:
    res = CheckResult(id="pct_chg_consistency", title="close/pre_close-1 与 pct_chg 一致性")
    if not table_exists(con, "stock_daily"):
        res.skipped = "stock_daily 不存在"
        return res
    where, args = ctx.where()
    extra = " AND " if where else " WHERE "
    base = (
        f"{not_suspended_sql()} AND pre_close > 0 AND close IS NOT NULL "
        f"AND typeof(pct_chg) IN ('real','integer')"
    )
    dev = "ABS((close/pre_close - 1) * 100 - pct_chg)"
    # 缺失计数（不报错，只做透明化）
    missing = con.execute(
        f"SELECT COUNT(*) FROM stock_daily{where}{extra}{not_suspended_sql()} "
        f"AND pre_close > 0 AND close IS NOT NULL "
        f"AND typeof(pct_chg) NOT IN ('real','integer')", args
    ).fetchone()[0]
    rows = con.execute(
        f"SELECT code, trade_date, close, pre_close, pct_chg, {dev} AS deviation "
        f"FROM stock_daily{where}{extra}{base} AND {dev} > ? "
        f"ORDER BY deviation DESC", (*args, TOLERANCE_PCT)
    ).fetchall()
    checked = con.execute(
        f"SELECT COUNT(*) FROM stock_daily{where}{extra}{base}", args
    ).fetchone()[0]
    res.metrics = {"rows_checked": checked, "rows_pct_missing": missing,
                   "tolerance_pct": TOLERANCE_PCT, "violations": len(rows)}
    if rows:
        codes = {r["code"] for r in rows}
        dates = {r["trade_date"] for r in rows}
        res.add(Finding(
            check_id=res.id, kind="pct_price_mismatch", severity="ERROR",
            entity="stock_daily",
            message=f"{len(rows)} 行 pct_chg 与 close/pre_close 偏差超过 {TOLERANCE_PCT} 个百分点",
            impact={"rows": len(rows), "codes": len(codes), "days": len(dates)},
            samples=[
                {**dict(r), "deviation": round(r["deviation"], 6)}
                for r in rows[: ctx.samples]
            ],
        ))
    if missing:
        res.notes.append(f"{missing} 行 pct_chg 缺失（空串/NULL），按缺失处理，未计为不一致")
    if not res.findings:
        res.notes.append(f"{checked} 行通过一致性检查")
    return res
