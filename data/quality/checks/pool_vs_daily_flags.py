"""G10 口径独立性：limit_up_pool 的 up/down 与 stock_daily 的 is_limit_up/down。

两套口径**不得互相反推**：
- limit_up_pool 是涨停/跌停/炸板池（源库 st_limit_stock），按「触板」口径；
- stock_daily 的 is_limit_up/is_limit_down 是「收盘仍封在涨跌停价」口径。

若按全池比较会产生大量假阳性（覆盖差异）。因此只对 **(code, trade_date) 同时存在于
stock_daily** 的行比较，报同 code 同日的口径分歧行数与分歧率，并给出已覆盖 code 数。

实测证据（为什么必须限定交集）：2026-11-27 全池 up=417、stock_daily is_limit_up=114；
但同 code 同日交集内是 102 vs 114。按全池比会产出 631 个假阳性 code-day。

源库 kind 映射（迁移正确性交叉验证）：st_limit_stock.kind 的 zt/dt/zb 分别映射为
limit_up_pool.limit_type 的 up/down/break；四天 zt 计数 516/372/417/226 与 up 完全一致。

这不是 ERROR：分歧率低属正常口径差异；只有分歧率异常高（>50%）才升 WARN，
提示可能有一侧口径整体错位。
"""
from __future__ import annotations

from .base import CheckResult, Context, Finding, table_exists

# 分歧率超过此值视为口径整体错位（不是逐行脏数据）
DIVERGENCE_WARN_RATE = 0.5


def run(con, ctx: Context) -> CheckResult:
    res = CheckResult(id="pool_vs_daily_flags", title="涨停池与日线涨跌停标记的口径独立性")
    if not table_exists(con, "limit_up_pool"):
        res.skipped = "limit_up_pool 不存在"
        return res
    if not table_exists(con, "stock_daily"):
        res.skipped = "stock_daily 不存在"
        return res
    daily_cols = {r[1] for r in con.execute("PRAGMA table_info(stock_daily)")}
    if not {"is_limit_up", "is_limit_down"} <= daily_cols:
        res.skipped = "stock_daily 缺 is_limit_up / is_limit_down 列"
        return res
    pool_cols = {r[1] for r in con.execute("PRAGMA table_info(limit_up_pool)")}
    if "limit_type" not in pool_cols:
        res.skipped = "limit_up_pool 缺 limit_type 列"
        return res

    where, args = ctx.where("p.trade_date")
    row = con.execute(
        f"""
        WITH pool AS (
            SELECT code, trade_date,
                   MAX(CASE WHEN limit_type='up' THEN 1 ELSE 0 END) AS up,
                   MAX(CASE WHEN limit_type='down' THEN 1 ELSE 0 END) AS dn
            FROM limit_up_pool GROUP BY code, trade_date
        )
        SELECT
          COUNT(*) AS overlap_pairs,
          COUNT(DISTINCT p.code) AS overlap_codes,
          SUM(CASE WHEN p.up=1 AND COALESCE(d.is_limit_up,0)=1 THEN 1 ELSE 0 END) AS both_up,
          SUM(CASE WHEN p.up=1 AND COALESCE(d.is_limit_up,0)=0 THEN 1 ELSE 0 END) AS pool_up_only,
          SUM(CASE WHEN COALESCE(d.is_limit_up,0)=1 AND p.up=0 THEN 1 ELSE 0 END) AS daily_up_only,
          SUM(CASE WHEN p.dn=1 AND COALESCE(d.is_limit_down,0)=1 THEN 1 ELSE 0 END) AS both_dn,
          SUM(CASE WHEN p.dn=1 AND COALESCE(d.is_limit_down,0)=0 THEN 1 ELSE 0 END) AS pool_dn_only,
          SUM(CASE WHEN COALESCE(d.is_limit_down,0)=1 AND p.dn=0 THEN 1 ELSE 0 END) AS daily_dn_only
        FROM pool p
        JOIN stock_daily d ON d.code = p.code AND d.trade_date = p.trade_date
        {where}
        """,
        args,
    ).fetchone()

    stats = {k: (row[k] or 0) for k in (
        "overlap_pairs", "overlap_codes", "both_up", "pool_up_only",
        "daily_up_only", "both_dn", "pool_dn_only", "daily_dn_only")}
    up_union = stats["both_up"] + stats["pool_up_only"] + stats["daily_up_only"]
    dn_union = stats["both_dn"] + stats["pool_dn_only"] + stats["daily_dn_only"]
    up_div = stats["pool_up_only"] + stats["daily_up_only"]
    dn_div = stats["pool_dn_only"] + stats["daily_dn_only"]
    up_rate = round(up_div / up_union, 4) if up_union else 0.0
    dn_rate = round(dn_div / dn_union, 4) if dn_union else 0.0

    res.metrics = {
        **stats,
        "up_divergence_rows": up_div, "up_divergence_rate": up_rate,
        "down_divergence_rows": dn_div, "down_divergence_rate": dn_rate,
    }
    if not stats["overlap_pairs"]:
        res.notes.append("stock_daily 与 limit_up_pool 无同 code 同日交集，无法比较")
        return res

    worst = max(up_rate, dn_rate)
    severity = "WARN" if worst > DIVERGENCE_WARN_RATE else "INFO"
    res.add(Finding(
        check_id=res.id, kind="pool_vs_daily_caliber", severity=severity,
        entity="stock_daily",
        message=(f"同 code 同日交集 {stats['overlap_pairs']} 对（{stats['overlap_codes']} 只）中，"
                 f"涨停口径分歧 {up_div} 行（{up_rate * 100:.1f}%）、"
                 f"跌停口径分歧 {dn_div} 行（{dn_rate * 100:.1f}%）"),
        impact={"overlap_pairs": stats["overlap_pairs"],
                "overlap_codes": stats["overlap_codes"],
                "up_divergence_rows": up_div, "up_divergence_rate": up_rate,
                "down_divergence_rows": dn_div, "down_divergence_rate": dn_rate},
        samples=[{
            "up_pool_only": stats["pool_up_only"],
            "up_daily_only": stats["daily_up_only"],
            "up_both": stats["both_up"],
            "down_pool_only": stats["pool_dn_only"],
            "down_daily_only": stats["daily_dn_only"],
            "down_both": stats["both_dn"],
        }],
        note=("两套口径独立，不得互相反推：limit_up_pool 为触板口径，"
              "stock_daily.is_limit_* 为收盘封板口径；比较已限制在 stock_daily 已覆盖 code 上"),
    ))
    return res
