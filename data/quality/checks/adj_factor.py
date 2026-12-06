"""adj_factor 单调性 / 连续性异常。

口径（见 data/docs/baostock-backfill-report.md §3）：adj_factor = 最近复权事件的
``foreAdjustFactor``，前复权基准为最新交易日，因此沿时间轴应**非递减**（最新为 1.0，
越早越小）。逐股按 trade_date 排序检查：

- adj_factor 缺失 / <=0 → WARN（无法还原不复权价）
- 相邻交易日 adj_factor 变小 → ERROR（复权基准倒挂，前复权序列会失真）
- 单日跳变超过 2 倍或低于 1/2 → WARN（多数是除权事件，但需人工确认；
  不能直接判错，因为没有外部除权表可对照）
- 同一股票同一交易日重复出现不同 adj_factor → ERROR
"""
from __future__ import annotations

from .base import CheckResult, Context, Finding, table_exists

_LAG = """
SELECT code, trade_date, close, adj_factor,
       LAG(adj_factor) OVER (PARTITION BY code ORDER BY trade_date) AS prev_factor,
       LAG(trade_date) OVER (PARTITION BY code ORDER BY trade_date) AS prev_date
FROM stock_daily
"""


def run(con, ctx: Context) -> CheckResult:
    res = CheckResult(id="adj_factor", title="adj_factor 单调性与连续性")
    if not table_exists(con, "stock_daily"):
        res.skipped = "stock_daily 不存在"
        return res
    where, args = ctx.where()
    scope = f" WHERE {where[len(' WHERE '):]}" if where else ""

    missing = con.execute(
        f"SELECT code, trade_date, close, adj_factor FROM stock_daily{where}"
        f"{' AND ' if where else ' WHERE '}"
        f"(adj_factor IS NULL OR adj_factor <= 0) ORDER BY trade_date, code", args
    ).fetchall()
    decrease = con.execute(
        f"WITH x AS ({_LAG}{scope}) SELECT * FROM x "
        f"WHERE prev_factor IS NOT NULL AND adj_factor < prev_factor - 1e-9 "
        f"ORDER BY code, trade_date", args
    ).fetchall()
    jumps = con.execute(
        f"WITH x AS ({_LAG}{scope}) SELECT * FROM x "
        f"WHERE prev_factor IS NOT NULL AND prev_factor > 0 "
        f"AND (adj_factor/prev_factor > 2.0 OR adj_factor/prev_factor < 0.5) "
        f"ORDER BY code, trade_date", args
    ).fetchall()
    dup = con.execute(
        f"SELECT code, trade_date, COUNT(DISTINCT adj_factor) AS n "
        f"FROM stock_daily{where}{' AND ' if where else ' WHERE '}"
        f"adj_factor IS NOT NULL GROUP BY code, trade_date HAVING n > 1", args
    ).fetchall()
    changes = con.execute(
        f"WITH x AS ({_LAG}{scope}) SELECT COUNT(*) FROM x "
        f"WHERE prev_factor IS NOT NULL AND ABS(adj_factor - prev_factor) > 1e-9", args
    ).fetchone()[0]

    res.metrics = {"rows_missing_or_nonpositive": len(missing),
                   "rows_decreasing": len(decrease),
                   "rows_jump": len(jumps),
                   "codes_with_factor_change": changes,
                   "duplicate_factor_per_day": len(dup)}
    if missing:
        res.add(Finding(
            check_id=res.id, kind="adj_missing", severity="WARN",
            entity="stock_daily",
            message=f"{len(missing)} 行 adj_factor 缺失或非正，无法还原不复权价",
            impact={"rows": len(missing), "codes": len({r["code"] for r in missing}),
                    "days": len({r["trade_date"] for r in missing})},
            samples=[dict(r) for r in missing[: ctx.samples]],
        ))
    if decrease:
        res.add(Finding(
            check_id=res.id, kind="adj_decreasing", severity="ERROR",
            entity="stock_daily",
            message=f"{len(decrease)} 处 adj_factor 随时间递减（前复权基准倒挂）",
            impact={"rows": len(decrease), "codes": len({r["code"] for r in decrease})},
            samples=[dict(r) for r in decrease[: ctx.samples]],
        ))
    if jumps:
        res.add(Finding(
            check_id=res.id, kind="adj_jump", severity="WARN",
            entity="stock_daily",
            message=(
                f"{len(jumps)} 处 adj_factor 单日跳变超过 2 倍或低于 1/2，"
                "需人工确认是否对应除权"
            ),
            impact={"rows": len(jumps), "codes": len({r["code"] for r in jumps})},
            samples=[dict(r) for r in jumps[: ctx.samples]],
            note="无外部除权表可对照，只提示不判错；同比例的价格跳变属于合法除权",
        ))
    if dup:
        res.add(Finding(
            check_id=res.id, kind="adj_duplicate", severity="ERROR",
            entity="stock_daily",
            message=f"{len(dup)} 个 (code, trade_date) 存在多个不同 adj_factor",
            impact={"rows": len(dup), "codes": len({r["code"] for r in dup})},
            samples=[dict(r) for r in dup[: ctx.samples]],
        ))
    if not res.findings:
        res.notes.append("adj_factor 单调、无跳变，覆盖率 100%")
    return res
