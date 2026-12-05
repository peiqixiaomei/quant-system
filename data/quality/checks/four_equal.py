"""四值全等检查：open==high==low==close。

- 四值全等且 volume=0 / 空串 → 停牌合法特征，不报；
- 四值全等但 volume>0 → 可疑（正常交易日不可能四价完全相等且还有成交）。
  注意：一字板（开盘即封死涨跌停）确实会出现四值相等且有成交，这是合法形态。
  因此只在「四值相等 + 有成交 + 且收盘价不等于理论涨跌停价」时报 WARN，
  避免把一字板当成脏数据。

理论涨跌停价用 Decimal 计算，与 data/migrate/common.py 的 round_price 同口径。
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from .base import CheckResult, Context, Finding, not_suspended_sql, table_exists

_FOUR_EQUAL = "open IS NOT NULL AND open = high AND high = low AND low = close"


# 一字板可能落在任一板别/ST 阈值上（含退市整理期 10%），不依赖 is_st 单值
_CANDIDATE_BANDS = (5.0, 10.0, 20.0, 30.0)


def _round_price(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _is_limit_board(close: float, pre_close: float) -> bool:
    """收盘价是否落在任一标准涨跌停价上（含退市整理期 10%）。"""
    for band in _CANDIDATE_BANDS:
        up = _round_price(pre_close * (1 + band / 100.0))
        dn = _round_price(pre_close * (1 - band / 100.0))
        if abs(close - up) <= 0.011 or abs(close - dn) <= 0.011:
            return True
    return False


def run(con, ctx: Context) -> CheckResult:
    res = CheckResult(id="four_equal", title="四值全等（区分停牌与一字板）")
    if not table_exists(con, "stock_daily"):
        res.skipped = "stock_daily 不存在"
        return res
    where, args = ctx.where()
    extra = " AND " if where else " WHERE "

    with_volume = con.execute(
        f"SELECT code, trade_date, open, high, low, close, pre_close, volume, "
        f"amount, pct_chg, is_st "
        f"FROM stock_daily{where}{extra}{_FOUR_EQUAL} AND {not_suspended_sql()} "
        f"ORDER BY trade_date, code", args
    ).fetchall()
    suspended = con.execute(
        f"SELECT COUNT(*) FROM stock_daily{where}{extra}{_FOUR_EQUAL} "
        f"AND NOT {not_suspended_sql()}", args).fetchone()[0]

    at_limit, suspicious = 0, []
    for r in with_volume:
        row = dict(r)
        pre = row["pre_close"]
        close = row["close"]
        if pre is None or pre <= 0 or close is None:
            suspicious.append(row)
            continue
        if _is_limit_board(float(close), float(pre)):
            at_limit += 1
        else:
            suspicious.append(row)

    res.metrics = {"four_equal_with_volume_at_limit": at_limit,
                   "four_equal_suspended": suspended,
                   "four_equal_suspicious": len(suspicious)}
    if suspicious:
        res.add(Finding(
            check_id=res.id, kind="four_equal_with_volume", severity="WARN",
            entity="stock_daily",
            message=(f"{len(suspicious)} 行四值全等且有成交，但收盘价不在理论涨跌停价上"
                     "（非一字板，疑似停牌行被标了成交量或价格被填充）"),
            impact={"rows": len(suspicious),
                    "codes": len({r["code"] for r in suspicious}),
                    "days": len({r["trade_date"] for r in suspicious})},
            samples=suspicious[: ctx.samples],
        ))
    if not res.findings:
        res.notes.append(
            f"四值全等 {at_limit + suspended} 行，全部为停牌（{suspended}）或一字板（{at_limit}）")
    return res
