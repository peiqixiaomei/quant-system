"""pre_close 链连续性：pre_close 是否等于上一交易日 close（复权口径按因子换算）。

pct_chg_consistency 只校验 ``close/pre_close-1 == pct_chg``，pre_close 本身错了它查不出来。
本检查补上这一盲区：

- 按 code 排序取 ``lag(close)``、``lag(adj_factor)``、``lag(trade_date)``；
- 期望 ``expected = prev_close * adj_factor / prev_adj``（两者非空且 >0）；
  adj 未变时 expected = prev_close；
- 容差 ``max(0.011, expected*1e-4)``（前复权价是浮点，不是两位小数）；
- 分类：
  1. 超容差且 adj 未变且 prev_adj 非空 → ERROR（真实断链）；
  2. adj 变化：前复权序列已在除权日整体重述，pre_close 可能等于 prev_close
     （未换算）或等于换算值，两者都判 OK；都不符才 INFO「除权日口径不明」，
     不判 ERROR（不能凭单日因子变化断定断链）；
  3. prev_adj 为 NULL → INFO「前一日 adj_factor 缺失，无法判定」；
  4. 距上一交易日 >10 天（长期停牌复牌）→ INFO，pre_close 可能按复牌基准重算。
- 链式自洽：``|(close/prev_close-1)*100 - pct_chg| > 1pp`` 且 adj 未变 → ERROR
  （pct_chg 与价格序列矛盾，回测会算出假涨跌幅）。

停牌行（volume<=0/空串）跳过。
"""
from __future__ import annotations

from .base import (
    CheckResult,
    Context,
    Finding,
    not_suspended_sql,
    partial_severity,
    table_exists,
)

PRICE_TOL = 0.011
REL_TOL = 1e-4
CHAIN_PCT_TOL = 1.0
LONG_GAP_DAYS = 10

_COLS = ("code", "trade_date", "close", "pre_close", "pct_chg", "adj_factor", "volume")


def _where(ctx: Context) -> tuple[str, tuple]:
    clauses, args = [], []
    if ctx.start:
        clauses.append("trade_date >= ?")
        args.append(ctx.start)
    if ctx.end:
        clauses.append("trade_date <= ?")
        args.append(ctx.end)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", tuple(args)


def _days_between(start: str, end: str) -> int | None:
    from datetime import date
    try:
        return (date.fromisoformat(str(end)[:10]) - date.fromisoformat(str(start)[:10])).days
    except (TypeError, ValueError):
        return None


def _adj_changed(adj, prev_adj) -> bool:
    if adj is None or prev_adj is None:
        return False
    return abs(float(adj) - float(prev_adj)) > 1e-9


def run(con, ctx: Context) -> CheckResult:
    res = CheckResult(id="pre_close_chain", title="pre_close 与上一交易日 close 的连续性")
    if not table_exists(con, "stock_daily"):
        res.skipped = "stock_daily 不存在"
        return res
    cols = {r[1] for r in con.execute("PRAGMA table_info(stock_daily)")}
    if not {"close", "pre_close", "adj_factor"} <= cols:
        res.skipped = "stock_daily 缺 close / pre_close / adj_factor 列"
        return res

    where, args = _where(ctx)
    rows = con.execute(
        f"""
        WITH lagged AS (
            SELECT {', '.join(_COLS)},
                   LAG(close) OVER w AS prev_close,
                   LAG(adj_factor) OVER w AS prev_adj,
                   LAG(trade_date) OVER w AS prev_date
            FROM stock_daily{where}
            WINDOW w AS (PARTITION BY code ORDER BY trade_date)
        )
        SELECT * FROM lagged
        WHERE prev_date IS NOT NULL AND {not_suspended_sql()}
        """,
        args,
    ).fetchall()

    broken, adj_missing, long_gap, chain_mismatch = [], [], [], []
    adj_switch_ok, adj_switch_unclear = [], []
    checked = 0
    for r in rows:
        pre = r["pre_close"]
        prev_close = r["prev_close"]
        if pre is None or prev_close is None:
            continue
        checked += 1
        adj = r["adj_factor"]
        prev_adj = r["prev_adj"]
        gap = _days_between(r["prev_date"], r["trade_date"])
        changed = _adj_changed(adj, prev_adj)
        row = dict(r)
        row["gap_days"] = gap
        row["adj_changed"] = changed

        # --- pre_close 链 ---
        if prev_adj is None or float(prev_adj) <= 0:
            adj_missing.append(row)
            continue
        prev_adj_f = float(prev_adj)
        adj_f = float(adj) if adj is not None and float(adj) > 0 else None
        expected_converted = (float(prev_close) * adj_f / prev_adj_f
                              if adj_f is not None else None)
        candidates = [float(prev_close)]
        if expected_converted is not None:
            candidates.append(expected_converted)
        tol = max(PRICE_TOL, abs(float(prev_close)) * REL_TOL)
        row["expected_pre_close"] = (
            round(expected_converted, 6) if expected_converted is not None else None)
        matched = any(abs(float(pre) - c) <= tol for c in candidates)

        if matched:
            if changed:
                adj_switch_ok.append(row)
        elif gap is not None and gap > LONG_GAP_DAYS:
            long_gap.append(row)
        elif changed:
            # 除权日：前复权序列整体重述，不能凭单日因子变化断定断链
            adj_switch_unclear.append(row)
        else:
            broken.append(row)

        # --- 链式 pct 自洽（adj 未变才可比） ---
        pct = r["pct_chg"]
        if (not changed and isinstance(pct, (int, float))
                and (gap is None or gap <= LONG_GAP_DAYS)):
            chain_pct = (float(r["close"]) / float(prev_close) - 1) * 100
            if abs(chain_pct - float(pct)) > CHAIN_PCT_TOL:
                chain_mismatch.append({
                    **row,
                    "chain_pct": round(chain_pct, 4),
                    "pct_chg_diff": round(chain_pct - float(pct), 4),
                })

    sev = partial_severity(ctx, "ERROR")
    res.metrics = {
        "rows_checked": checked,
        "broken_rows": len(broken),
        "adj_missing_rows": len(adj_missing),
        "long_gap_rows": len(long_gap),
        "chain_pct_mismatch_rows": len(chain_mismatch),
        "adj_switch_ok_rows": len(adj_switch_ok),
        "adj_switch_unclear_rows": len(adj_switch_unclear),
        "price_tolerance": PRICE_TOL,
        "chain_pct_tolerance_pp": CHAIN_PCT_TOL,
    }
    if broken:
        res.add(Finding(
            check_id=res.id, kind="pre_close_broken", severity=sev,
            entity="stock_daily",
            message=(f"{len(broken)} 行 pre_close 与上一交易日 close 断链"
                     "（adj 未变，真实断链；回测会用错涨跌幅）"),
            impact={"rows": len(broken),
                    "codes": len({r["code"] for r in broken})},
            samples=broken[: ctx.samples],
            note=("expected_pre_close = prev_close * adj_factor / prev_adj；"
                  "容差 max(0.011, expected*1e-4)"),
        ))
    if chain_mismatch:
        res.add(Finding(
            check_id=res.id, kind="chain_pct_mismatch", severity=sev,
            entity="stock_daily",
            message=(f"{len(chain_mismatch)} 行 close/prev_close 的链式涨幅与 pct_chg "
                     f"相差超过 {CHAIN_PCT_TOL:.0f}pp（adj 未变，价格序列与涨跌幅矛盾）"),
            impact={"rows": len(chain_mismatch),
                    "codes": len({r["code"] for r in chain_mismatch})},
            samples=chain_mismatch[: ctx.samples],
            note=("若上一交易日与当日之间整行缺失，pre_close 会取自缺失日，"
                  "表现为疑似丢行；与 source_row_fidelity 交叉确认"),
        ))
    if adj_switch_unclear:
        res.add(Finding(
            check_id=res.id, kind="pre_close_adj_switch_unclear", severity="INFO",
            entity="stock_daily",
            message=(f"{len(adj_switch_unclear)} 行处于 adj_factor 变化日，"
                     "pre_close 既不等于前收也不等于换算值，口径不明（不判断链）"),
            impact={"rows": len(adj_switch_unclear),
                    "codes": len({r["code"] for r in adj_switch_unclear})},
            samples=adj_switch_unclear[: ctx.samples],
            note="前复权序列在除权日整体重述，单日因子变化不足以断定断链",
        ))
    if adj_missing:
        res.add(Finding(
            check_id=res.id, kind="pre_close_undeterminable", severity="INFO",
            entity="stock_daily",
            message=(f"{len(adj_missing)} 行前一日 adj_factor 缺失，无法换算 pre_close 期望值"),
            impact={"rows": len(adj_missing)},
            samples=adj_missing[: ctx.samples],
        ))
    if long_gap:
        res.add(Finding(
            check_id=res.id, kind="pre_close_long_gap", severity="INFO",
            entity="stock_daily",
            message=(f"{len(long_gap)} 行距上一交易日超过 {LONG_GAP_DAYS} 天，"
                     "pre_close 可能按复牌基准重算，不做断链判定"),
            impact={"rows": len(long_gap),
                    "codes": len({r["code"] for r in long_gap})},
            samples=long_gap[: ctx.samples],
        ))
    if not res.findings:
        res.notes.append(f"{checked} 行 pre_close 链连续，链式涨幅与 pct_chg 一致")
    return res
