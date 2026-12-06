"""amount / volume 与价格量级合理性（G1 类：成交量单位错误）。

canonical 库的 close 是前复权价，amount 是元、volume 是股，因此当日均价应为
``amount / volume``，与**不复权价** ``close / adj_factor`` 同量级，且必须落在当日
``[low, high] / adj_factor`` 区间内（留 5% 余量）。

判定：
- 均价超出当日高低价区间 5% → ERROR（价格/成交量单位或复权因子错配）
- 均价相对不复权收盘价偏离超过 50% → ERROR（典型 100 倍/手→股 单位错误）
停牌行跳过；adj_factor 缺失的行无法还原不复权价，跳过并计数。

新股豁免：上市首 5 个交易日（``ROW_NUMBER() <= 5``）无涨跌幅限制、换手极宽，
amount/volume 与不复权收盘天然偏离 >50%，数据本身无误，故只对量级检查豁免
（豁免行数记入 metrics/notes）。

但库内最早交易日那批 code 只是**数据窗口左截断**，不是新股：其首行即窗口首日，
前 5 日应照常检查。故豁免条件为 ``rn <= 5 AND 该 code 首行日期 > 全库最早交易日``；
只有真正 IPO 的代码才享受豁免（canonical 实测 4 行 vs 左截断 19,580 行）。
``vwap_outside_daily_range`` 比的是当日 [low, high]，新股同样成立，不豁免。
"""
from __future__ import annotations

from .base import CheckResult, Context, Finding, not_suspended_sql, table_exists

_BASE = (
    f"{not_suspended_sql()} AND amount > 0 AND close > 0 AND adj_factor > 0 "
    f"AND low > 0 AND high > 0"
)


def run(con, ctx: Context) -> CheckResult:
    res = CheckResult(id="price_volume", title="amount/volume 与价格量级合理性（G1）")
    if not table_exists(con, "stock_daily"):
        res.skipped = "stock_daily 不存在"
        return res
    where, args = ctx.where()
    extra = " AND " if where else " WHERE "
    vwap = "(amount/volume)"
    raw_close = "(close/adj_factor)"
    raw_low = "(low/adj_factor)"
    raw_high = "(high/adj_factor)"
    # 上市首 5 个交易日序号（按 code 在库内交易日排序）+ 每个 code 的首行日期 +
    # 全库最早交易日。仅用于量级检查豁免：首行即全库最早交易日的 code 是数据窗口
    # 左截断，不是新股，不豁免。
    ranked = (
        "WITH firsts AS (SELECT code, MIN(trade_date) AS fd FROM stock_daily "
        "GROUP BY code), "
        "bounds AS (SELECT MIN(trade_date) AS gmin FROM stock_daily), "
        "ranked AS (SELECT d.*, "
        "ROW_NUMBER() OVER (PARTITION BY d.code ORDER BY d.trade_date) AS rn "
        "FROM stock_daily d) "
    )
    joined = ("FROM ranked r JOIN firsts f ON r.code = f.code "
              "CROSS JOIN bounds b ")
    new_listing = "r.rn <= 5 AND f.fd > b.gmin"

    outside = con.execute(
        f"SELECT code, trade_date, volume, amount, close, low, high, adj_factor, "
        f"{vwap} AS vwap, {raw_close} AS raw_close "
        f"FROM stock_daily{where}{extra}{_BASE} "
        f"AND ({vwap} < {raw_low}*0.95 OR {vwap} > {raw_high}*1.05) "
        f"ORDER BY ABS({vwap}/{raw_close} - 1) DESC", args
    ).fetchall()
    # 量级检查在 joined 视图上做，列一律 r. 前缀（r.code 与 f.code 同名）。
    rvwap = "(r.amount/r.volume)"
    rraw_close = "(r.close/r.adj_factor)"
    rmag_cond = f"ABS({rvwap}/{rraw_close} - 1) > 0.5"
    rbase = (
        "r.volume IS NOT NULL AND TRIM(CAST(r.volume AS TEXT)) <> '' "
        "AND r.volume > 0 AND r.amount > 0 AND r.close > 0 AND r.adj_factor > 0 "
        "AND r.low > 0 AND r.high > 0"
    )
    magnitude = con.execute(
        f"{ranked}SELECT r.code, r.trade_date, r.volume, r.amount, r.close, "
        f"r.adj_factor, {rvwap} AS vwap, {rraw_close} AS raw_close, r.rn "
        f"{joined}{where}{extra}{rbase} "
        f"AND {rmag_cond} AND NOT ({new_listing}) "
        f"ORDER BY ABS({rvwap}/{rraw_close} - 1) DESC", args
    ).fetchall()
    exempted = con.execute(
        f"{ranked}SELECT COUNT(*) {joined}{where}{extra}{rbase} "
        f"AND {rmag_cond} AND {new_listing}", args
    ).fetchone()[0]
    checked = con.execute(
        f"SELECT COUNT(*) FROM stock_daily{where}{extra}{_BASE}", args
    ).fetchone()[0]
    skipped = con.execute(
        f"SELECT COUNT(*) FROM stock_daily{where}{extra}{not_suspended_sql()} "
        f"AND amount > 0 AND (adj_factor IS NULL OR adj_factor <= 0)", args
    ).fetchone()[0]

    res.metrics = {"rows_checked": checked, "rows_skipped_no_adj": skipped,
                   "vwap_outside_range": len(outside), "magnitude_error": len(magnitude),
                   "magnitude_exempt_new_listing": exempted}
    if outside:
        res.add(Finding(
            check_id=res.id, kind="vwap_outside_daily_range", severity="ERROR",
            entity="stock_daily",
            message=f"{len(outside)} 行 amount/volume 落在当日高低价区间之外（单位或复权错配）",
            impact={"rows": len(outside), "codes": len({r["code"] for r in outside}),
                    "days": len({r["trade_date"] for r in outside})},
            samples=[dict(r) for r in outside[: ctx.samples]],
        ))
    if magnitude:
        res.add(Finding(
            check_id=res.id, kind="volume_unit_error", severity="ERROR",
            entity="stock_daily",
            message=f"{len(magnitude)} 行均价与不复权收盘价偏离超过 50%（典型 G1 单位错误）",
            impact={"rows": len(magnitude),
                    "codes": len({r["code"] for r in magnitude}),
                    "days": len({r["trade_date"] for r in magnitude})},
            samples=[dict(r) for r in magnitude[: ctx.samples]],
            note=(f"已豁免上市首 5 个交易日的 {exempted} 行量级偏离"
                  if exempted else None),
        ))
    if skipped:
        res.notes.append(f"{skipped} 行因 adj_factor 缺失无法还原不复权价，跳过量级检查")
    if exempted:
        res.notes.append(
            f"上市首 5 个交易日豁免 {exempted} 行量级检查（新股无涨跌幅限制）")
    if not res.findings:
        res.notes.append(f"{checked} 行均价落在当日价格区间内")
    return res
