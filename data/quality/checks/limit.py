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
4. **band 模型过期**（WARN/ERROR）：主板 ST 的价格实际遵守 10% 上限，而代码按
   ``is_st`` 推算成 5%。**只报口径过期，绝不改 is_st、不改任何数据。**

   ``ST_BAND_WIDEN_DATE = "2026-07-06"`` 起沪深主板 ST 的涨跌幅限制同断点由 5%
   放宽到 10%（价格上限在该日切换，两个独立数据源同时验证：日线 high 与
   ``limit_up_pool`` 的触板口径）。canonical 数据与 ``is_st`` 本身是对的，错的是
   把 band 硬编码成 ``ST → 5%`` 的模型，因此 ``is_limit_up`` / ``is_limit_down``
   在该日之后被系统性错标。

   判定：候选为**沪深**主板（非 300/301/302、688/689、BJ）、``is_st=1``、
   ``adj_factor=1.0``、非停牌、``pre_close>0`` 的行。沪市实测断点前越过 5% 上限
   0 行、断点后约 150 行（2026-12-06 只读快照 151 行 / 17 码，随回填漂移），
   收盘精确封 ±10% 限价 36 行 / 10 码，与深市同向。
   若 ``high > 5% 限价 + tol`` 且 ``high <= 10% 限价 + tol``，该行证明当日限制
   >5% 且 ≤10% → ``band_model_stale``（WARN）；若 ``high > 10% 限价 + tol`` →
   ``band_model_impossible``（ERROR，说明 ST 身份与价格带宽真的不符，例如 ST 却在
   20% 板）。容差用比率 ``tol_pp = 0.011 / pre_close * 100 + 0.05``，避免低价股
   1 tick 误判。

   与子检查 2 的关系：``pct_beyond_st_band`` 按**单行**是否越过 5% 阈值报，
   ``band_model_stale`` 按**码聚合 + 价格上限证明**报模型口径过期，两者对同一批数据
   同时命中是**预期行为**，不是重复。前者回答「这行越界了吗」，后者回答「整个 band
   模型是不是过期了」；保留两条，不为了去重删掉前者。

实现要点：理论涨跌停价用 ``Decimal`` + ROUND_HALF_UP 计算（与
``data/migrate/common.py`` 的 ``round_price`` 完全一致）。不能用 SQLite ``ROUND``：
其浮点实现会把 2.565 算成 2.56（正确应为 2.57），制造大量假阳性。用错误判据在
2026-07-06 前的 ST 段会得到 190 行 / 97 码假阳性，真实越界是 0 行。
为控制成本，只把「已标记涨跌停」或「涨幅接近/越过板别阈值」的行取到 Python 重算。

停牌行（volume<=0 / 空串）全部跳过。
"""
from __future__ import annotations

import csv
import json
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from data.limits import limit_band_pct

from .base import CheckResult, Context, Finding, not_suspended_sql, table_exists

# 容差（个百分点）：低价股 1 tick 的涨跌幅可能偏离板别阈值 1pp 以上
#
# 注意：这个 SQL 常量**故意保持日期无关**，ST 一律按 5% 算。它只用于筛候选集：
# 5% 算出的下界（阈值 -2pp）比日期感知的 10% 更宽，是安全超集，不会漏行。
# 改成日期感知会收窄候选集，反而漏掉断点后 ST 越界的行。真正的 band 判定在
# Python 里由 ``_band`` → ``data.limits.limit_band_pct`` 按 trade_date 做。
_BAND = (
    "CASE WHEN substr(code,8,2)='BJ' THEN 30.0 "
    "WHEN substr(code,1,3) IN ('688','689','300','301','302') THEN 20.0 "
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

# 沪深主板 ST 涨跌幅限制由 5% 放宽到 10% 的断点日（单日切换，两所同步）。
# 依据：价格上限在该日切换，日线 high 与 limit_up_pool 的触板口径两个独立数据源
# 同时验证——前段停在 ~5%，后段出现 5.5%~10%；沪市断点前越 5% 上限 0 行、
# 断点后约 150 行，收盘精确封 ±10% 限价 36 行 / 10 码（2026-12-06 快照，随回填漂移）。
ST_BAND_WIDEN_DATE = "2026-07-06"

# band_model_stale 的候选范围：**沪深**主板（非创业板/科创板/北交所）ST、未复权、非停牌。
# 沪市主板 ST 实测同样在 2026-07-06 切换（断点前越 5% 上限 0 行、断点后约 150 行），
# 与深市同断点，故一并纳入。
# high > pre_close*1.03 只是安全下界（5% 限价 + 至少 1 tick 容差必然高于 1.03 倍），
# 真正的判定在 Python 里用 Decimal 限价做。
_MAIN_BOARD_ST = (
    f"{not_suspended_sql()} AND pre_close > 0 AND high IS NOT NULL "
    f"AND COALESCE(is_st,0)=1 AND adj_factor = 1.0 "
    f"AND substr(code,1,3) NOT IN ('300','301','302','688','689') "
    f"AND substr(code,8,2) != 'BJ' "
    f"AND high > pre_close * 1.03"
)


def _where(ctx: Context) -> tuple[str, tuple]:
    clauses, args = [], []
    if ctx.start:
        clauses.append("trade_date >= ?")
        args.append(ctx.start)
    if ctx.end:
        clauses.append("trade_date <= ?")
        args.append(ctx.end)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", tuple(args)


def _band(code: str, is_st: bool, trade_date: str | None = None) -> float:
    """板别涨跌幅上限（%）。口径唯一来源：``data.limits.limit_band_pct``。

    日期感知：沪深主板 ST 自 ``ST_BAND_WIDEN_DATE`` 起同断点由 5% 放宽到 10%。
    ``trade_date=None`` 按最新口径（主板 ST 取 10%）。
    """
    return limit_band_pct(code, is_st, trade_date)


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


def _stale_tol_pp(pre_close: float) -> float:
    """band_model_stale 容差（pp）：按 1 tick 在 pre_close 上折合的比率 + 0.05。"""
    return 0.011 / pre_close * 100.0 + 0.05


def _sample_row(r: dict) -> dict:
    pre = float(r["pre_close"])
    return {
        "code": r["code"], "trade_date": r["trade_date"],
        "pre_close": pre, "high": r["high"], "close": r["close"],
        "limit_up_5pct": _round_price(pre * 1.05),
        "limit_up_10pct": _round_price(pre * 1.10),
        "tol_pp": round(_stale_tol_pp(pre), 3),
        "sealed_10pct": abs(float(r["close"]) - _round_price(pre * 1.10)) < 1e-9
                        and abs(float(r["close"]) - float(r["high"])) < 1e-9,
    }


def _aggregate_by_code(rows: list[dict], ctx: Context
                       ) -> tuple[list[dict], list[dict], int, int]:
    """按 code 聚合：行数 >=5 的单列（含 1~3 条样本），<5 的只计数。

    返回 (listed, top_codes, collapsed_codes, collapsed_rows)。``top_codes`` 是
    全部码的轻量汇总（行数降序，截断到 ctx.samples），让被折叠的码也能被看到。
    listed 为空时返回空列表，由调用方补一条汇总样本，保证 samples 非空。
    """
    by_code: dict[str, list[dict]] = {}
    for r in rows:
        by_code.setdefault(r["code"], []).append(r)
    listed, collapsed_codes, collapsed_rows = [], 0, 0
    rollup = []
    for code in sorted(by_code):
        rs = sorted(by_code[code], key=lambda x: x["trade_date"])
        entry = {"code": code, "rows": len(rs),
                 "first_date": rs[0]["trade_date"],
                 "last_date": rs[-1]["trade_date"],
                 "samples": [_sample_row(x) for x in rs[:3]]}
        rollup.append(entry)
        if len(rs) < 5:
            collapsed_codes += 1
            collapsed_rows += len(rs)
            continue
        listed.append(entry)
    rollup.sort(key=lambda x: (-x["rows"], x["code"]))
    listed.sort(key=lambda x: (-x["rows"], x["code"]))
    return listed, rollup[: ctx.samples], collapsed_codes, collapsed_rows


def _stale_fallback_sample(rows: list[dict]) -> dict:
    rs = sorted(rows, key=lambda x: (x["code"], x["trade_date"]))
    return {
        "code": "(collapsed)", "codes": len({r["code"] for r in rs}),
        "rows": len(rs),
        "samples": [_sample_row(x) for x in rs[:3]],
    }


def _stale_impact(rows: list[dict], collapsed_codes: int) -> dict:
    dates = sorted(r["trade_date"] for r in rows)
    return {
        "rows": len(rows), "codes": len({r["code"] for r in rows}),
        "date_start": dates[0] if dates else None,
        "date_end": dates[-1] if dates else None,
        "collapsed_codes": collapsed_codes,
    }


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
        band = _band(code, is_st, r["trade_date"])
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

    # --- 子检查 4：band 模型过期 -------------------------------------------
    stale_where, stale_args = _where(ctx)
    stale_extra = " AND " if stale_where else " WHERE "
    stale_rows = con.execute(
        f"SELECT code, trade_date, pre_close, high, close, is_st "
        f"FROM stock_daily{stale_where}{stale_extra}{_MAIN_BOARD_ST}", stale_args
    ).fetchall()
    stale, impossible = [], []
    for r in stale_rows:
        pre = float(r["pre_close"])
        high = float(r["high"])
        tol = _stale_tol_pp(pre)
        up5 = _round_price(pre * 1.05)
        up10 = _round_price(pre * 1.10)
        up5_pct = (up5 / pre - 1) * 100
        up10_pct = (up10 / pre - 1) * 100
        high_pct = (high / pre - 1) * 100
        row = dict(r)
        if high_pct > up10_pct + tol:
            impossible.append(row)
        elif high_pct > up5_pct + tol:
            stale.append(row)

    (stale_listed, stale_top, stale_collapsed_codes,
     stale_collapsed_rows) = _aggregate_by_code(stale, ctx)
    (imp_listed, imp_top, imp_collapsed_codes,
     imp_collapsed_rows) = _aggregate_by_code(impossible, ctx)

    res.metrics = {
        "candidate_rows": len(rows),
        "band_model_stale_candidate_rows": len(stale_rows),
        "band_model_stale_rows": len(stale),
        "band_model_stale_codes": len({r["code"] for r in stale}),
        "band_model_stale_collapsed_codes": stale_collapsed_codes,
        "band_model_stale_collapsed_rows": stale_collapsed_rows,
        "band_model_impossible_rows": len(impossible),
        "band_model_impossible_codes": len({r["code"] for r in impossible}),
        "band_model_impossible_collapsed_codes": imp_collapsed_codes,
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
            message=(f"{len(delist_ok)} 行 ST 股票涨跌幅越过板别上限，"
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
            message=(f"{len(beyond_st)} 行 ST 股票涨跌幅越过板别上限（{tail}）"),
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
    def _stale_samples(listed, top):
        # 行数 >=5 的码单列；若一个都没有，退化为按行数取 top，避免样本为空。
        src = listed if listed else top
        shown = src[: ctx.samples]
        return shown, max(0, len(src) - len(shown)), len(src)

    if stale:
        samples, truncated, total_codes = _stale_samples(stale_listed, stale_top)
        imp = _stale_impact(stale, stale_collapsed_codes)
        imp.update({"listed_codes": len(stale_listed),
                    "truncated_codes": truncated, "sampled_codes": total_codes})
        res.add(Finding(
            check_id=res.id, kind="band_model_stale", severity="WARN",
            entity="st_main_board",
            message=(f"{len(stale)} 行（{imp['codes']} 码）主板 ST 价格越过 5% 上限但"
                     f"未越过 10% 上限：按 ST 推算应为 5%，实际价格遵守 10% 上限，"
                     f"疑似 band 模型过期（{ST_BAND_WIDEN_DATE} 起沪深主板 ST 同断点放宽到 10%）。"
                     f"另有 {stale_collapsed_codes} 码越界行数 <5 已折叠仅计数"
                     f"（共 {stale_collapsed_rows} 行）；"
                     f"样本给出 {len(samples)}/{total_codes} 码"
                     + (f"，另有 {truncated} 码因 ctx.samples 截断" if truncated else "")
                     + "。"),
            impact=imp,
            samples=samples or [_stale_fallback_sample(stale)],
            note=("只报口径过期，不改 is_st、不改任何数据；is_limit_up/down 在该断点后"
                  "被系统性错标，需在回填收尾时统一重算（restamp_limit_flags），本检查不做"),
        ))
    if impossible:
        samples, truncated, total_codes = _stale_samples(imp_listed, imp_top)
        imp = _stale_impact(impossible, imp_collapsed_codes)
        imp.update({"listed_codes": len(imp_listed),
                    "truncated_codes": truncated, "sampled_codes": total_codes})
        res.add(Finding(
            check_id=res.id, kind="band_model_impossible", severity="ERROR",
            entity="st_main_board",
            message=(f"{len(impossible)} 行（{imp['codes']} 码）主板 ST 的 high 越过 10% 上限："
                     "band 模型过期无法解释，ST 身份与价格带宽真的不符（疑似 is_st 标记错）"),
            impact=imp,
            samples=samples or [_stale_fallback_sample(impossible)],
            note="ST 却在 20% 板等情形；需人工核对 is_st 来源",
        ))
    if not res.findings:
        res.notes.append("标记与价格一致，未发现越过板别上限的交易日")
    return res
