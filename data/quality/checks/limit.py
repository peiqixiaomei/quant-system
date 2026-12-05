"""涨跌停判定 vs 当日实际涨跌幅合理性。

三条子检查：
1. **标记与价格不一致**（ERROR）：按契约口径（板别阈值 + 收盘=理论涨跌停价 + 收盘即
   当日最高/最低）重算 is_limit_up/down，与库内标记不符。
2. **涨跌幅越过板别上限**（ERROR/WARN）：|pct_chg| 超过所在板别阈值（主板 10%、
   ST 主板 5%、创业板/科创板 20%、北交所 30%）加容差。排除每只股票的前 5 个
   交易日（注册制新股无涨跌停限制）。非 ST 记 ERROR，ST 记 WARN。

   ST 越界**绝不放宽 5% 阈值**。退市整理期按 10% 限价属正常，但只有被
   ``--delist-period-file`` 明确声明为退市整理期的 ``(code, trade_date)`` 才降
   INFO（kind ``pct_beyond_st_band_delist_period``）；不在声明区间内的仍为 WARN。
   未提供清单时行为不变，全部 WARN，并在消息里分别给出「降级 0 行 / 仍 WARN M 行」。
3. **涨停但涨幅远小于阈值**（WARN）：标记为涨停/跌停，但实际涨幅比理论限价低
   1 个百分点以上。

实现要点：理论涨跌停价用 ``Decimal`` + ROUND_HALF_UP 计算（与
``data/migrate/common.py`` 的 ``round_price`` 完全一致）。不能用 SQLite ``ROUND``：
其浮点实现会把 2.565 算成 2.56（正确应为 2.57），制造大量假阳性。
为控制成本，只把「已标记涨跌停」或「涨幅接近/越过板别阈值」的行取到 Python 重算。

停牌行（volume<=0 / 空串）全部跳过。
"""
from __future__ import annotations

import csv
import json
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from .base import CheckResult, Context, Finding, not_suspended_sql, table_exists

# 容差（个百分点）：低价股 1 tick 的涨跌幅可能偏离板别阈值 1pp 以上
_BAND = (
    "CASE WHEN substr(code,8,2)='BJ' THEN 30.0 "
    "WHEN substr(code,1,3) IN ('688','689','300','301') THEN 20.0 "
    "WHEN COALESCE(is_st,0)=1 THEN 5.0 ELSE 10.0 END"
)
_BASE = (
    f"{not_suspended_sql()} AND pre_close > 0 AND close IS NOT NULL "
    f"AND high IS NOT NULL AND low IS NOT NULL "
    f"AND typeof(pct_chg) IN ('real','integer')"
)
# 候选行：已标记涨跌停，或涨幅落在板别阈值 ±2pp 内（含越界）
_CANDIDATE = (
    f"(COALESCE(is_limit_up,0)=1 OR COALESCE(is_limit_down,0)=1 "
    f"OR ABS(pct_chg) >= ({_BAND}) - 2.0)"
)
_COLS = ("code", "trade_date", "open", "high", "low", "close", "pre_close",
         "pct_chg", "is_st", "is_limit_up", "is_limit_down")


def _where(ctx: Context) -> tuple[str, tuple]:
    clauses, args = [], []
    if ctx.start:
        clauses.append("trade_date >= ?")
        args.append(ctx.start)
    if ctx.end:
        clauses.append("trade_date <= ?")
        args.append(ctx.end)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", tuple(args)


def _band(code: str, is_st: bool) -> float:
    digits, suffix = code.split(".")
    if suffix == "BJ":
        return 30.0
    if digits.startswith(("688", "689", "300", "301")):
        return 20.0
    return 5.0 if is_st else 10.0


def _round_price(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _tol(pre_close: float) -> float:
    """涨跌幅容差（pp）：至少 1pp；低价股按 0.011 元折算后放宽。"""
    return max(1.0, 0.011 / pre_close * 100.0 + 0.5)


def _days_between(start: str, end: str) -> int | None:
    from datetime import date
    try:
        return (date.fromisoformat(end) - date.fromisoformat(start)).days
    except (TypeError, ValueError):
        return None


def load_delist_periods(path: str | Path) -> dict[str, list[tuple[str, str]]]:
    """读取退市整理期区间清单（只读本地 JSON/CSV，不联网）。

    格式：每行 ``code,start_date,end_date``（含首尾）。JSON 可为对象数组
    ``[{"code":..., "start_date":..., "end_date":...}]`` 或 CSV 文本。
    返回 ``{规范化 code: [(start, end), ...]}``。读不到或格式错误返回空字典，
    此时所有 ST 越界行保持 WARN（绝不放宽阈值）。
    """
    from data.collectors.schema import normalize_code

    p = Path(path)
    if not p.exists():
        return {}
    try:
        text = p.read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    records: list[dict] = []
    stripped = text.lstrip()
    if stripped.startswith("[") or stripped.startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return {}
        if isinstance(data, dict):
            data = data.get("periods") or data.get("rows") or []
        if isinstance(data, list):
            records = [d for d in data if isinstance(d, dict)]
    else:
        reader = csv.DictReader(text.splitlines())
        records = [dict(r) for r in reader]

    out: dict[str, list[tuple[str, str]]] = {}
    for rec in records:
        code = normalize_code(rec.get("code"))
        start = str(rec.get("start_date") or "").strip()[:10]
        end = str(rec.get("end_date") or "").strip()[:10]
        if not code or not start or not end:
            continue
        out.setdefault(code, []).append((start, end))
    return out


def _in_delist_period(code: str, trade_date: str,
                      periods: dict[str, list[tuple[str, str]]]) -> bool:
    """(code, trade_date) 是否落在声明区间内，区间含首尾。"""
    for start, end in periods.get(code, ()):
        if start <= trade_date <= end:
            return True
    return False


def _impact(rows) -> dict:
    return {"rows": len(rows), "codes": len({r["code"] for r in rows}),
            "days": len({r["trade_date"] for r in rows})}


def run(con, ctx: Context) -> CheckResult:
    res = CheckResult(id="limit_flags", title="涨跌停判定与当日涨跌幅合理性")
    if not table_exists(con, "stock_daily"):
        res.skipped = "stock_daily 不存在"
        return res
    where, args = _where(ctx)
    extra = " AND " if where else " WHERE "

    prev_date_expr = (
        "(SELECT MAX(p.trade_date) FROM stock_daily p "
        "WHERE p.code = stock_daily.code AND p.trade_date < stock_daily.trade_date)"
    )
    # 该股第几个交易日（1 起）。注册制新股上市前 5 个交易日无涨跌幅限制。
    seq_expr = (
        "(SELECT COUNT(*) FROM stock_daily q WHERE q.code = stock_daily.code "
        "AND q.trade_date <= stock_daily.trade_date)"
    )
    rows = con.execute(
        f"SELECT {', '.join(_COLS)}, {prev_date_expr} AS prev_date, "
        f"{seq_expr} AS seq FROM stock_daily{where}{extra}{_BASE} AND {_CANDIDATE}", args
    ).fetchall()

    periods = load_delist_periods(ctx.delist_period_file) if ctx.delist_period_file else {}
    mismatch, beyond_nonst, beyond_st, suspicious, resumed = [], [], [], [], []
    delist_ok = []
    for r in rows:
        code = r["code"]
        pre = float(r["pre_close"])
        close = float(r["close"])
        high, low = float(r["high"]), float(r["low"])
        pct = float(r["pct_chg"])
        is_st = bool(r["is_st"])
        band = _band(code, is_st)
        up = _round_price(pre * (1 + band / 100.0))
        dn = _round_price(pre * (1 - band / 100.0))
        up_pct = (up / pre - 1) * 100
        dn_pct = (dn / pre - 1) * 100
        row = dict(r)
        exp_up = abs(close - up) <= 0.011 and close >= high - 0.011
        exp_dn = abs(close - dn) <= 0.011 and close <= low + 0.011
        if bool(r["is_limit_up"]) != exp_up or bool(r["is_limit_down"]) != exp_dn:
            mismatch.append({**row, "band": band, "limit_up_price": up, "limit_down_price": dn})
        # 上市前 5 个交易日无涨跌停限制，跳过越界判定
        if r["prev_date"] is not None and (r["seq"] or 0) > 5:
            tol = _tol(pre)
            if pct > up_pct + tol or pct < dn_pct - tol:
                gap_days = _days_between(r["prev_date"], r["trade_date"])
                enriched = {**row, "band": band, "tol_pct": round(tol, 3),
                            "gap_days": gap_days}
                if gap_days is not None and gap_days > 10:
                    # 长期停牌后复牌首日：涨跌幅不受板别限制，属真实行情
                    resumed.append(enriched)
                elif is_st:
                    # ST 越界：仅当 (code, trade_date) 被声明为退市整理期才降 INFO
                    if _in_delist_period(code, r["trade_date"], periods):
                        delist_ok.append(enriched)
                    else:
                        beyond_st.append(enriched)
                else:
                    beyond_nonst.append(enriched)
        # 低价股一个 tick 就占好几个百分点，容差同样随 tick 放宽
        sus_tol = _tol(pre)
        if bool(r["is_limit_up"]) and pct < up_pct - sus_tol:
            suspicious.append(row)
        elif bool(r["is_limit_down"]) and pct > dn_pct + sus_tol:
            suspicious.append(row)

    res.metrics = {
        "candidate_rows": len(rows),
        "flag_mismatch_rows": len(mismatch),
        "beyond_band_rows": len(beyond_nonst) + len(beyond_st) + len(delist_ok),
        "beyond_band_nonst_rows": len(beyond_nonst),
        "beyond_band_st_rows": len(beyond_st),
        "beyond_band_st_delist_period_rows": len(delist_ok),
        "delist_period_file_provided": ctx.delist_period_file is not None,
        "delist_period_entries": sum(len(v) for v in periods.values()),
        "resume_after_suspension_rows": len(resumed),
        "suspicious_rows": len(suspicious),
    }
    if mismatch:
        res.add(Finding(
            check_id=res.id, kind="limit_flag_vs_price", severity="ERROR",
            entity="stock_daily",
            message=f"{len(mismatch)} 行 is_limit_up/down 与理论涨跌停价不符",
            impact=_impact(mismatch),
            samples=[dict(r) for r in mismatch[: ctx.samples]],
        ))
    if beyond_nonst:
        res.add(Finding(
            check_id=res.id, kind="pct_beyond_band", severity="ERROR",
            entity="non_st",
            message=(f"{len(beyond_nonst)} 行非 ST 股票涨跌幅越过板别上限"
                     "（疑似除权未复权、长期停牌复牌或 pre_close 错误）"),
            impact=_impact(beyond_nonst),
            samples=[dict(r) for r in beyond_nonst[: ctx.samples]],
            note=("样本多为长期停牌后复牌（pre_close 仍为停牌前收盘）或退市整理期首日，"
                  "库内 pre_close 未按复牌基准更新；回测若用 close/pre_close 会得到假涨跌幅"),
        ))
    if delist_ok:
        res.add(Finding(
            check_id=res.id, kind="pct_beyond_st_band_delist_period", severity="INFO",
            entity="st",
            message=(f"{len(delist_ok)} 行 ST 股票涨跌幅越过 5% 上限，"
                     "但已按 --delist-period-file 声明为退市整理期（10% 限价属正常）"),
            impact=_impact(delist_ok),
            samples=[dict(r) for r in delist_ok[: ctx.samples]],
            note="已按 --delist-period-file 声明为退市整理期，10% 限价属正常",
        ))
    if beyond_st:
        n_declared = len(delist_ok)
        if periods:
            tail = (f"命中退市整理期降级 {n_declared} 行，"
                    f"仍为 WARN 的 {len(beyond_st)} 行不在任何声明区间内")
        elif ctx.delist_period_file:
            tail = (f"命中退市整理期降级 0 行、仍为 WARN 的 {len(beyond_st)} 行；"
                    f"已提供 --delist-period-file 但未解析出有效区间，故这些行无法确认")
        else:
            tail = (f"命中退市整理期降级 0 行、仍为 WARN 的 {len(beyond_st)} 行；"
                    "未提供退市整理期清单，故这些行无法确认")
        res.add(Finding(
            check_id=res.id, kind="pct_beyond_st_band", severity="WARN",
            entity="st",
            message=(f"{len(beyond_st)} 行 ST 股票涨跌幅越过 5% 上限（{tail}）"),
            impact=_impact(beyond_st),
            samples=[dict(r) for r in beyond_st[: ctx.samples]],
            note=("退市整理期按 10% 限价，is_st 标记仍为 1，不能直接判为脏数据；"
                  "如需确认请用 --delist-period-file 声明区间，阈值不放宽"),
        ))
    if resumed:
        res.add(Finding(
            check_id=res.id, kind="resume_after_suspension", severity="INFO",
            entity="stock_daily",
            message=(f"{len(resumed)} 行涨幅越过板别上限，但距上一交易日超过 10 天"
                     "（长期停牌后复牌，复牌首日不受涨跌幅限制，属真实行情）"),
            impact=_impact(resumed),
            samples=[dict(r) for r in resumed[: ctx.samples]],
        ))
    if suspicious:
        res.add(Finding(
            check_id=res.id, kind="limit_flag_suspicious", severity="WARN",
            entity="stock_daily",
            message=f"{len(suspicious)} 行标记涨停/跌停但涨幅比理论限价低 1 个百分点以上",
            impact=_impact(suspicious),
            samples=[dict(r) for r in suspicious[: ctx.samples]],
        ))
    if not res.findings:
        res.notes.append("标记与价格一致，未发现越过板别上限的交易日")
    return res
