"""涨跌分布 11 档合计 = 当日有效样本数（逐日全量扫描）。

有效样本：非停牌行（volume > 0）且 pct_chg 为数值（空串/NULL/文本均不算）。
档位与 data/migrate/verify.py、backend 保持一致：左闭右开，两端开区间。

判定：
- 11 档合计 != 有效样本数 → ERROR（档位覆盖漏值，属于口径错误）
- 存在非停牌但 pct_chg 非数值的行 → WARN（当日样本被静默丢弃）
逐日扫描，所有不合规交易日都进 samples（最多 ctx.samples 天）。
"""
from __future__ import annotations

from .base import CheckResult, Context, Finding, not_suspended_sql, table_exists

BUCKETS = [
    ("<=-10", None, -10), ("-10~-7", -10, -7), ("-7~-5", -7, -5),
    ("-5~-3", -5, -3), ("-3~-1", -3, -1), ("-1~1", -1, 1),
    ("1~3", 1, 3), ("3~5", 3, 5), ("5~7", 5, 7), ("7~10", 7, 10),
    (">=10", 10, None),
]

NUMERIC = "typeof(pct_chg) IN ('real','integer')"


def _bucket_sum_sql() -> str:
    parts = []
    for name, lo, hi in BUCKETS:
        conds = []
        if lo is not None:
            conds.append(f"pct_chg >= {lo}")
        if hi is not None:
            conds.append(f"pct_chg < {hi}")
        cond = " AND ".join(conds) if conds else "1=1"
        alias = name.replace("<=", "le").replace(">=", "ge")
        alias = alias.replace("<", "lt").replace(">", "gt").replace("~", "_").replace("-", "m")
        parts.append(f"SUM(CASE WHEN {cond} THEN 1 ELSE 0 END) AS b_{alias}")
    return ",\n".join(parts)


def run(con, ctx: Context) -> CheckResult:
    res = CheckResult(id="breadth_11buckets", title="涨跌分布 11 档合计 = 当日有效样本数")
    if not table_exists(con, "stock_daily"):
        res.skipped = "stock_daily 不存在"
        return res
    where, args = ctx.where()
    join = " AND " if where else " WHERE "
    sql = (
        f"SELECT trade_date, COUNT(*) AS rows_total, "
        f"SUM(CASE WHEN {NUMERIC} THEN 1 ELSE 0 END) AS sample, "
        f"SUM(CASE WHEN NOT ({NUMERIC}) THEN 1 ELSE 0 END) AS unparseable, "
        f"{_bucket_sum_sql()} "
        f"FROM stock_daily{where}{join}{not_suspended_sql()} "
        f"GROUP BY trade_date ORDER BY trade_date"
    )
    bad_sum, bad_parse = [], []
    total_days = 0
    for r in con.execute(sql, args):
        total_days += 1
        d = dict(r)
        bsum = sum(v for k, v in d.items() if k.startswith("b_"))
        sample = d["sample"] or 0
        if bsum != sample:
            bad_sum.append({"trade_date": d["trade_date"], "bucket_sum": bsum,
                            "sample": sample, "rows_total": d["rows_total"]})
        if d["unparseable"]:
            bad_parse.append({"trade_date": d["trade_date"],
                              "unparseable": d["unparseable"],
                              "rows_total": d["rows_total"]})
    res.metrics = {"days_scanned": total_days,
                   "days_bucket_sum_mismatch": len(bad_sum),
                   "days_with_unparseable_pct": len(bad_parse)}
    if bad_sum:
        res.add(Finding(
            check_id=res.id, kind="bucket_sum_mismatch", severity="ERROR",
            entity="all_days",
            message=f"{len(bad_sum)} 个交易日的 11 档合计 != 有效样本数",
            impact={"days": len(bad_sum)},
            samples=bad_sum[: ctx.samples],
        ))
    if bad_parse:
        res.add(Finding(
            check_id=res.id, kind="unparseable_pct_chg", severity="WARN",
            entity="all_days",
            message=(
                f"{len(bad_parse)} 个交易日存在 pct_chg 非数值（空串/文本）的停牌外行，"
                "样本被静默丢弃"
            ),
            impact={"days": len(bad_parse),
                    "rows": sum(x["unparseable"] for x in bad_parse)},
            samples=bad_parse[: ctx.samples],
        ))
    if not res.findings:
        res.notes.append(f"扫描 {total_days} 个交易日，11 档合计均等于有效样本数")
    return res
