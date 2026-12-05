"""OHLC 关系：high >= max(open,close) >= min(open,close) >= low，且价格为正。

停牌行（volume<=0/空串）跳过——停牌行四值可全等且由上游按前收填充，
不参与本检查（见 four_equal 检查）。
"""
from __future__ import annotations

from .base import CheckResult, Context, Finding, not_suspended_sql, table_exists

_BASE = (
    f"{not_suspended_sql()} AND open IS NOT NULL AND high IS NOT NULL "
    f"AND low IS NOT NULL AND close IS NOT NULL"
)


def run(con, ctx: Context) -> CheckResult:
    res = CheckResult(id="ohlc_relation", title="OHLC 关系与价格正值")
    if not table_exists(con, "stock_daily"):
        res.skipped = "stock_daily 不存在"
        return res
    where, args = ctx.where()
    extra = " AND " if where else " WHERE "

    rows = con.execute(
        f"SELECT code, trade_date, open, high, low, close "
        f"FROM stock_daily{where}{extra}{_BASE} "
        f"AND (high < MAX(open, close) OR low > MIN(open, close) OR high < low) "
        f"ORDER BY trade_date, code", args
    ).fetchall()
    nonpositive = con.execute(
        f"SELECT code, trade_date, open, high, low, close "
        f"FROM stock_daily{where}{extra}{_BASE} "
        f"AND (open <= 0 OR high <= 0 OR low <= 0 OR close <= 0) "
        f"ORDER BY trade_date, code", args
    ).fetchall()
    checked = con.execute(
        f"SELECT COUNT(*) FROM stock_daily{where}{extra}{_BASE}", args
    ).fetchone()[0]

    res.metrics = {"rows_checked": checked, "relation_violations": len(rows),
                   "nonpositive_prices": len(nonpositive)}
    if rows:
        res.add(Finding(
            check_id=res.id, kind="ohlc_relation", severity="ERROR",
            entity="stock_daily",
            message=f"{len(rows)} 行违反 high>=max(open,close)>=min(open,close)>=low",
            impact={"rows": len(rows), "codes": len({r["code"] for r in rows}),
                    "days": len({r["trade_date"] for r in rows})},
            samples=[dict(r) for r in rows[: ctx.samples]],
        ))
    if nonpositive:
        res.add(Finding(
            check_id=res.id, kind="nonpositive_price", severity="ERROR",
            entity="stock_daily",
            message=f"{len(nonpositive)} 行存在 <=0 的价格",
            impact={"rows": len(nonpositive),
                    "codes": len({r["code"] for r in nonpositive}),
                    "days": len({r["trade_date"] for r in nonpositive})},
            samples=[dict(r) for r in nonpositive[: ctx.samples]],
        ))
    if not res.findings:
        res.notes.append(f"{checked} 行通过 OHLC 关系检查")
    return res
