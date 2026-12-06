"""池表可用性：日期差集、board_count 语义、字段非空率。

池表指 limit_up_pool / fund_flow / lhb_seat / sector_daily。它们不随本次
stock_daily 回填变化，覆盖口径要与股票池覆盖率分开看。

三项断言：
1. **日期差集**：以池表自身首尾区间为界，stock_daily 有而池表没有的交易日。
   这是**源端缺失**（旧库 st_limit_stock 本身只有 129 天），不是迁移丢失；
   按年统计并给样本日期，回填未完成时降级 INFO。
2. **board_count 语义**：``board_count IS NULL`` 当且仅当 ``limit_type != 'up'``。
   这是契约语义（连板数只对涨停有意义），违反才报 ERROR。
3. **表可用性**：sector_daily 的 rank/up_count/down_count/amount、lhb_seat 的
   天数。数据不足以支撑板块/龙虎榜类结论时输出 INFO，不能显示成「通过」。

同时给出池表对 stock_meta 的 code 覆盖，供结论行区分「stock_daily 覆盖不足」
与「池表覆盖良好」。
"""
from __future__ import annotations

from .base import CheckResult, Context, Finding, partial_severity, table_exists

POOL_TABLES = ("limit_up_pool", "fund_flow", "lhb_seat", "sector_daily")
# 这些表按 code 对齐股票池；sector_daily 的主键是 sector_code，不参与 code 覆盖
CODE_TABLES = ("limit_up_pool", "fund_flow", "lhb_seat")

# 字段可用性门槛：非空率低于此值视为「不足以支撑结论」
_MIN_NONNULL_RATE = 0.5


def _date_range(con, table: str) -> tuple[str | None, str | None]:
    row = con.execute(
        f"SELECT MIN(trade_date), MAX(trade_date) FROM {table}").fetchone()
    return (row[0], row[1]) if row else (None, None)


def _missing_days(con, table: str, lo: str, hi: str) -> list[str]:
    return [r[0] for r in con.execute(
        "SELECT DISTINCT trade_date FROM stock_daily "
        "WHERE trade_date BETWEEN ? AND ? "
        "AND trade_date NOT IN (SELECT trade_date FROM " + table + ") "
        "ORDER BY trade_date", (lo, hi))]


def _pool_code_coverage(con, table: str) -> dict | None:
    if not table_exists(con, "stock_meta"):
        return None
    total = con.execute("SELECT COUNT(*) FROM stock_meta").fetchone()[0]
    if not total:
        return None
    covered = con.execute(
        f"SELECT COUNT(*) FROM (SELECT DISTINCT code FROM {table} "
        f"INTERSECT SELECT code FROM stock_meta)").fetchone()[0]
    return {"covered": covered, "pool_total": total,
            "coverage_rate": round(covered / total, 4)}


def _nonnull_rate(con, table: str, column: str) -> dict:
    cols = {r[1] for r in con.execute(f'PRAGMA table_info("{table}")')}
    if column not in cols:
        return {"column": column, "present": False, "rows": 0, "nonnull": 0,
                "rate": None}
    rows, nonnull = con.execute(
        f'SELECT COUNT(*), COUNT("{column}") FROM {table}').fetchone()
    return {"column": column, "present": True, "rows": rows, "nonnull": nonnull,
            "rate": round(nonnull / rows, 4) if rows else 0.0}


def run(con, ctx: Context) -> CheckResult:
    res = CheckResult(id="pool_calendar", title="池表日期与字段可用性")
    if not table_exists(con, "stock_daily"):
        res.skipped = "stock_daily 不存在"
        return res
    present = [t for t in POOL_TABLES if table_exists(con, t)]
    if not present:
        res.skipped = "库内无池表（limit_up_pool / fund_flow / lhb_seat / sector_daily）"
        return res

    res.metrics = {"tables": {}}

    # --- 1. 日期差集（按年） ---
    gaps: dict[str, dict] = {}
    for table in present:
        lo, hi = _date_range(con, table)
        if not lo or not hi:
            continue
        missing = _missing_days(con, table, lo, hi)
        by_year: dict[str, int] = {}
        for d in missing:
            by_year[d[:4]] = by_year.get(d[:4], 0) + 1
        res.metrics["tables"][table] = {
            "date_min": lo, "date_max": hi,
            "days": con.execute(
                f"SELECT COUNT(DISTINCT trade_date) FROM {table}").fetchone()[0],
            "missing_days": len(missing),
            "missing_by_year": dict(sorted(by_year.items())),
        }
        if missing:
            gaps[table] = {"missing": missing, "lo": lo, "hi": hi,
                           "by_year": dict(sorted(by_year.items()))}

    # --- 2. board_count 语义 ---
    if table_exists(con, "limit_up_pool"):
        bad = [dict(r) for r in con.execute(
            "SELECT code, trade_date, limit_type, board_count FROM limit_up_pool "
            "WHERE (board_count IS NULL) <> (limit_type <> 'up') "
            "ORDER BY trade_date, code LIMIT ?", (ctx.samples,))]
        n_bad = con.execute(
            "SELECT COUNT(*) FROM limit_up_pool "
            "WHERE (board_count IS NULL) <> (limit_type <> 'up')").fetchone()[0]
        res.metrics["board_count_semantics_violations"] = n_bad
        if n_bad:
            res.add(Finding(
                check_id=res.id, kind="board_count_semantics", severity="ERROR",
                entity="limit_up_pool",
                message=(f"{n_bad} 行 board_count 语义不符"
                         "（应为：board_count 非 NULL 当且仅当 limit_type='up'）"),
                impact={"rows": n_bad},
                samples=bad,
            ))

    # --- 3. 表可用性 ---
    availability: dict[str, dict] = {}
    weak: list[str] = []
    if table_exists(con, "sector_daily"):
        rates = [_nonnull_rate(con, "sector_daily", c)
                 for c in ("rank", "up_count", "down_count", "amount")]
        days = con.execute(
            "SELECT COUNT(DISTINCT trade_date) FROM sector_daily").fetchone()[0]
        availability["sector_daily"] = {"days": days, "columns": rates}
        if any((r["rate"] or 0) < _MIN_NONNULL_RATE for r in rates):
            weak.append("sector_daily")
    if table_exists(con, "lhb_seat"):
        days = con.execute(
            "SELECT COUNT(DISTINCT trade_date) FROM lhb_seat").fetchone()[0]
        availability["lhb_seat"] = {"days": days}
        if days < 60:
            weak.append("lhb_seat")
    res.metrics["availability"] = availability
    if weak:
        res.add(Finding(
            check_id=res.id, kind="table_insufficient", severity="INFO",
            entity=",".join(weak),
            message=(f"{'、'.join(weak)} 数据不足以支撑板块/龙虎榜类结论"
                     "（非零错误，仅提示不可据此下结论）"),
            impact={"tables": weak,
                    "detail": {t: availability[t] for t in weak}},
            samples=[],
            note=(
                "sector_daily 的 rank/up_count/down_count 大量为 NULL；"
                "lhb_seat 仅覆盖近期少量交易日"
            ),
        ))

    # --- 4. 池表 code 覆盖（供结论行区分） ---
    code_cov = {}
    for table in CODE_TABLES:
        if table_exists(con, table):
            cov = _pool_code_coverage(con, table)
            if cov:
                code_cov[table] = cov
    res.metrics["code_coverage"] = code_cov

    # --- 日期差集 findings（源端缺失） ---
    if gaps:
        sev = partial_severity(ctx, "WARN")
        for table, g in gaps.items():
            samples = [{"trade_date": d} for d in g["missing"][: ctx.samples]]
            res.add(Finding(
                check_id=res.id, kind="pool_missing_days", severity=sev,
                entity=table,
                message=(f"{table} 在其区间 {g['lo']}~{g['hi']} 内缺 "
                         f"{len(g['missing'])} 个 stock_daily 交易日"
                         + ("（回填未完成，降级 INFO）" if sev == "INFO" else "")),
                impact={"days": len(g["missing"]),
                        "by_year": g["by_year"],
                        "date_min": g["lo"], "date_max": g["hi"]},
                samples=samples,
                note=("源端缺失（旧库 st_limit_stock 等本身天数不足），"
                      "不是迁移丢失；按年计数见 impact.by_year"),
            ))

    if not res.findings:
        res.notes.append("池表日期覆盖完整、board_count 语义一致、字段可用性达标")
    return res
