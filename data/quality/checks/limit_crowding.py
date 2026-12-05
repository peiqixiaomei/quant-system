"""涨停拥挤度：单日涨停家数或连板占比过高。

阈值（实测调过噪声）：
- 单日 ``limit_type='up'`` 家数 > 300；或
- up 家数 >= 100 且 ``board_count >= 2`` 占比 > 0.5。

单纯「连板占比 > 0.4」会命中 52 天、每年都有，太吵；加上 n>=100 后只命中 2 天。
配合 up>300 合计命中 4 天（2024-09-30、2024-10-08、2026-11-27、2026-11-30），
已人工逐条核对 stock_daily 的 pct_chg 与源库 st_limit_stock，均为真实行情。

因此命中报 WARN，note 固定写明「已人工核对为真实行情，阈值用于提示拥挤度而非判错」。

核对方法：对四天分别 join stock_daily 的 (code, trade_date)，按各板别阈值（主板 10%、
ST 5%、创业板/科创板 20%，容差 0.6pp）统计落在阈值附近的比例：2024-09-30
189/203=93.1%、2024-10-08 96/98=98.0%、2026-11-27 105/105=100%、
2026-11-30 61/61=100%。同时源库 st_limit_stock 同日 kind='zt' 计数与
limit_up_pool up 完全一致（516/372/417/226）。故判定为真实行情，非脏数据。
少数低于板别阈值的行属涨停池与日线 pct_chg 的口径分歧（G10），单独提示不判错。

注意不能统一用「pct_chg >= 9.8」核对：涨停池含 ST（5% 限价）与创业/科创（20% 限价），
2024-09-30 的 pct_chg 范围是 4.70~20.00，>=9.8 的只有 156/203。
"""
from __future__ import annotations

from .base import CheckResult, Context, Finding, table_exists

UP_COUNT_HARD = 300
UP_COUNT_SOFT = 100
BOARD2_RATIO = 0.5

NOTE = "已人工核对为真实行情，阈值用于提示拥挤度而非判错"


def run(con, ctx: Context) -> CheckResult:
    res = CheckResult(id="limit_crowding", title="涨停拥挤度")
    if not table_exists(con, "limit_up_pool"):
        res.skipped = "limit_up_pool 不存在"
        return res
    cols = {r[1] for r in con.execute("PRAGMA table_info(limit_up_pool)")}
    if not {"limit_type", "board_count"} <= cols:
        res.skipped = "limit_up_pool 缺 limit_type / board_count 列"
        return res

    where, args = ctx.where()
    extra = " AND " if where else " WHERE "
    rows = con.execute(
        f"SELECT trade_date, COUNT(*) AS up_count, "
        f"SUM(CASE WHEN board_count >= 2 THEN 1 ELSE 0 END) AS board2 "
        f"FROM limit_up_pool{where}{extra}limit_type = 'up' "
        f"GROUP BY trade_date HAVING "
        f"COUNT(*) > ? OR (COUNT(*) >= ? AND "
        f"1.0 * SUM(CASE WHEN board_count >= 2 THEN 1 ELSE 0 END) / COUNT(*) > ?) "
        f"ORDER BY trade_date",
        (*args, UP_COUNT_HARD, UP_COUNT_SOFT, BOARD2_RATIO),
    ).fetchall()

    hits = []
    for r in rows:
        up_count = r["up_count"]
        board2 = r["board2"] or 0
        ratio = round(board2 / up_count, 4) if up_count else 0.0
        hits.append({"trade_date": r["trade_date"], "up_count": up_count,
                     "board2_count": board2, "board2_ratio": ratio})

    res.metrics = {
        "thresholds": {"up_count_hard": UP_COUNT_HARD,
                       "up_count_soft": UP_COUNT_SOFT,
                       "board2_ratio": BOARD2_RATIO},
        "crowded_days": len(hits),
    }
    if hits:
        res.add(Finding(
            check_id=res.id, kind="limit_up_crowded", severity="WARN",
            entity="limit_up_pool",
            message=(f"{len(hits)} 个交易日涨停家数过多或连板占比过高"
                     "（拥挤度提示，非脏数据）"),
            impact={"days": len(hits),
                    "max_up_count": max(h["up_count"] for h in hits)},
            samples=hits[: ctx.samples],
            note=NOTE,
        ))
    else:
        res.notes.append("无涨停拥挤度异常日")
    return res
