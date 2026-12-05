"""股票池覆盖率：stock_meta（股票池）与 stock_daily（已落地日线）的 code 集合对比。

这是判断「这份数据能不能拿去做回测」的第一道门槛：池子里 5327 只、日线只覆盖
1004 只时，即使所有一致性检查零 ERROR，结论也只对已覆盖的 18.8% 成立。

口径：
- 池优先取 ``stock_meta.code``；无该表时退回 ``stock_basic``；
- 覆盖 = stock_daily 中出现的 DISTINCT code（受 --start/--end 约束时表示该区间内有数据）；
- 按交易所（code 后缀 SH/SZ/BJ）与板块（main/chinext/star/bj）拆分覆盖明细；
- 回填期间（ctx.partial）降级 INFO，但数字必须明确报出，不能写成「无发现」。
"""
from __future__ import annotations

from .base import CheckResult, Context, Finding, partial_severity, table_exists

POOL_TABLES = ("stock_meta", "stock_basic")


def _load_pool(con, ctx: Context) -> tuple[list[dict] | None, str | None]:
    for table in POOL_TABLES:
        if not table_exists(con, table):
            continue
        cols = {r[1] for r in con.execute(f'PRAGMA table_info("{table}")')}
        if "code" not in cols:
            continue
        select = ["code"]
        select.append("name" if "name" in cols else "NULL AS name")
        select.append("board" if "board" in cols else "NULL AS board")
        select.append("is_st" if "is_st" in cols else "NULL AS is_st")
        rows = [dict(r) for r in con.execute(
            f'SELECT {", ".join(select)} FROM "{table}" '
            f"WHERE code IS NOT NULL AND TRIM(CAST(code AS TEXT)) <> ''"
        )]
        if rows:
            return rows, table
    return None, None


def _exchange(code: str) -> str:
    return code.rsplit(".", 1)[-1] if "." in code else "?"


def _board(code: str, board: str | None) -> str:
    if board:
        return board
    from data.collectors.schema import board_of
    try:
        return board_of(code)
    except Exception:  # noqa: BLE001 - 异常 code 不应让巡检崩掉
        return "unknown"


def _breakdown(rows: list[dict], covered: set[str], key: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in rows:
        k = r[key]
        bucket = out.setdefault(k, {"total": 0, "covered": 0})
        bucket["total"] += 1
        if r["code"] in covered:
            bucket["covered"] += 1
    for bucket in out.values():
        bucket["coverage_rate"] = (round(bucket["covered"] / bucket["total"], 4)
                                   if bucket["total"] else 0.0)
    return dict(sorted(out.items()))


def run(con, ctx: Context) -> CheckResult:
    res = CheckResult(id="pool_coverage", title="股票池覆盖率")
    if not table_exists(con, "stock_daily"):
        res.skipped = "stock_daily 不存在"
        return res

    pool, source = _load_pool(con, ctx)
    if pool is None:
        existing = [t for t in POOL_TABLES if table_exists(con, t)]
        res.skipped = (f"{existing[0]} 为空（股票池尚未落地）" if existing
                       else "无股票池表（stock_meta / stock_basic 均不可用）")
        return res

    where, args = ctx.where()
    covered = {r[0] for r in con.execute(
        f"SELECT DISTINCT code FROM stock_daily{where}", args)}

    for r in pool:
        r["exchange"] = _exchange(r["code"])
        r["board"] = _board(r["code"], r.get("board"))

    seen: set[str] = set()
    uniq: list[dict] = []
    for r in pool:
        if r["code"] not in seen:
            seen.add(r["code"])
            uniq.append(r)

    total = len(uniq)
    n_covered = sum(1 for r in uniq if r["code"] in covered)
    uncovered = [r for r in uniq if r["code"] not in covered]
    rate = round(n_covered / total, 6) if total else 0.0
    by_exchange = _breakdown(uniq, covered, "exchange")
    by_board = _breakdown(uniq, covered, "board")

    res.metrics = {
        "pool_source": source,
        "pool_total": total,
        "covered": n_covered,
        "uncovered": len(uncovered),
        "coverage_rate": rate,
        "by_exchange": by_exchange,
        "by_board": by_board,
    }

    if uncovered:
        sev = partial_severity(ctx, "WARN")
        res.add(Finding(
            check_id=res.id, kind="pool_uncovered", severity=sev,
            entity=source,
            message=(f"股票池 {total} 只，stock_daily 仅覆盖 {n_covered}/{total}"
                     f"（{rate * 100:.1f}%），缺 {len(uncovered)} 只"
                     + ("（回填未完成，降级 INFO）" if sev == "INFO" else "")),
            impact={"pool_total": total, "covered": n_covered,
                    "uncovered": len(uncovered), "coverage_rate": rate,
                    "by_exchange": by_exchange, "by_board": by_board},
            samples=uncovered[: ctx.samples],
            note=("按交易所/板块的覆盖明细见 impact；未覆盖股票在 stock_daily 中"
                  "没有任何日线行，基于该池的任何全市场统计都会被幸存者/覆盖偏差污染。"),
        ))
    else:
        res.notes.append(f"股票池 {total} 只全部被 stock_daily 覆盖")

    outside = covered - {r["code"] for r in uniq}
    if outside:
        res.metrics["daily_codes_not_in_pool"] = len(outside)
        res.notes.append(f"{len(outside)} 只日线 code 不在股票池内（池口径可能滞后）")
    return res
