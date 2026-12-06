"""免费源最小封装（只服务 data/ingest，不依赖 T2 的 collectors）。

每个函数返回统一结构的 dict 列表，字段名对齐契约，单位在函数内归一：
  sina_daily        -> open/high/low/close/volume(股)/amount(元)/turnover(%)/outstanding_share
  baostock_daily    -> 同上（volume 股、turnover %），作主源失败时的兜底
  akshare_limit_pool-> code/trade_date/limit_type/board_count/first_time/last_time

网络失败一律抛 SourceError，由调用方决定跳过并记录，不吞异常假装成功。
"""
from __future__ import annotations

import contextlib
import io
import time
from datetime import date, datetime

from data.migrate import common as C


class SourceError(RuntimeError):
    pass


def _retry(fn, tries: int = 3, delay: float = 1.0):
    last = None
    for i in range(tries):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 - 源站异常类型不统一
            last = e
            time.sleep(delay * (i + 1))
    raise SourceError(f"{getattr(fn, '__name__', 'call')} failed after {tries}: {last}")


def _sina_symbol(code: str) -> str:
    """'600000.SH' -> 'sh600000'。"""
    c, m = code.split(".")
    return f"{m.lower()}{c}"


# ------------------------------------------------------------------ sina

def sina_daily(code: str, start: str, end: str) -> list[dict]:
    """新浪日线（前复权）。volume 已是「股」，turnover 是小数需 *100 转 %。"""
    import akshare as ak

    sym = _sina_symbol(code)
    s = start.replace("-", "")
    e = end.replace("-", "")

    def call():
        # akshare 的 sina 接口会打进度条到 stderr，这里静默掉
        with contextlib.redirect_stderr(io.StringIO()):
            return ak.stock_zh_a_daily(symbol=sym, start_date=s, end_date=e, adjust="qfq")

    df = _retry(call)
    out = []
    for r in df.itertuples(index=False):
        d = r.date
        d = d.isoformat() if isinstance(d, (date, datetime)) else str(d)[:10]
        out.append({
            "code": code,
            "trade_date": d,
            "open": float(r.open),
            "high": float(r.high),
            "low": float(r.low),
            "close": float(r.close),
            "volume": int(r.volume),
            "amount": float(r.amount),
            "turnover": round(float(r.turnover) * 100.0, 4) if r.turnover is not None else None,
            "adj_factor": None,   # 新浪不给因子，留 NULL 不臆造
        })
    return out


# ------------------------------------------------------------------ baostock

_BS_LOGGED_IN = False


def _bs_login():
    global _BS_LOGGED_IN
    if _BS_LOGGED_IN:
        return
    import baostock as bs
    lg = bs.login()
    if lg.error_code != "0":
        raise SourceError(f"baostock login failed: {lg.error_msg}")
    _BS_LOGGED_IN = True


def bs_logout():
    global _BS_LOGGED_IN
    if _BS_LOGGED_IN:
        import baostock as bs
        with contextlib.redirect_stdout(io.StringIO()):
            bs.logout()
        _BS_LOGGED_IN = False


def _bs_symbol(code: str) -> str:
    c, m = code.split(".")
    return f"{m.lower()}.{c}"


def baostock_daily(code: str, start: str, end: str) -> tuple[list[dict], list[str]]:
    """baostock 日线（adjustflag=2 前复权）。volume 已是「股」，turn 已是 %。

    返回 (rows, suspended_dates)：
      - 停牌日 baostock 仍返回一行但 volume/amount/turn 为空，这些日期单独返回，
        调用方据此标记「已确认停牌」，既不写库也不反复重抓（停牌不参与统计）。
      - 无该代码/无数据时 rows 为空，由调用方判为不可得。
    """
    import baostock as bs

    _bs_login()
    sym = _bs_symbol(code)

    def call():
        return bs.query_history_k_data_plus(
            sym, "date,open,high,low,close,volume,amount,turn,pctChg,isST",
            start_date=start, end_date=end, frequency="d", adjustflag="2")

    rs = _retry(call)
    if rs.error_code != "0":
        raise SourceError(f"baostock {code}: {rs.error_msg}")
    out, suspended = [], []
    while rs.next():
        row = rs.get_row_data()
        d, o, h, lo, cl, v, amt, turn, pct = row[:9]
        is_st = row[9] if len(row) > 9 else ""
        if not cl:
            continue
        if not v or float(v) == 0:
            suspended.append(d)   # 停牌：有收盘价但无成交量
            continue
        out.append({
            "code": code, "trade_date": d,
            "open": float(o), "high": float(h), "low": float(lo), "close": float(cl),
            "volume": int(float(v)),
            "amount": float(amt) if amt else None,
            "turnover": float(turn) if turn else None,
            "adj_factor": None,
            # 逐日 ST（v0.3）；空串表示源未给，落 NULL 不臆造
            "is_st": None if is_st in (None, "") else int(is_st == "1"),
        })
    return out, suspended


# ------------------------------------------------------------------ akshare 涨停池

_POOL_COLS = {
    "代码": "code", "涨停价": "price", "涨跌幅": "pct",
    "连板数": "board_count", "首次封板时间": "first_time",
    "最后封板时间": "last_time", "炸板次数": "break_count",
}


def akshare_limit_pool(trade_date: str) -> list[dict]:
    """东财涨停/跌停/炸板池，仅支持最近 30 个交易日左右。

    返回 limit_type ∈ {up, down, break}，与迁移口径一致。
    """
    import akshare as ak

    d = trade_date.replace("-", "")
    specs = [
        ("up", "stock_zt_pool_em"),
        ("down", "stock_zt_pool_dtgc_em"),
        ("break", "stock_zt_pool_zbgc_em"),
    ]
    out = []
    for limit_type, fn_name in specs:
        fn = getattr(ak, fn_name, None)
        if fn is None:
            raise SourceError(f"akshare missing {fn_name}")

        def call(fn=fn):
            with contextlib.redirect_stderr(io.StringIO()):
                return fn(date=d)

        try:
            df = _retry(call, tries=2)
        except SourceError:
            # 跌停/炸板池对超期日期直接报错，视为该日无数据而非失败
            continue
        if df is None or len(df) == 0:
            continue
        for r in df.to_dict("records"):
            code6 = str(r.get("代码", "")).zfill(6)
            if C.classify_source_code(code6) != "a_share":
                continue
            first = r.get("首次封板时间")
            last = r.get("最后封板时间")
            out.append({
                "code": C.to_contract_code(code6),
                "trade_date": trade_date,
                "limit_type": limit_type,
                "board_count": int(r["连板数"]) if r.get("连板数") not in (None, "") else None,
                "first_time": _fmt_time(first),
                "last_time": _fmt_time(last),
            })
    return out


def _fmt_time(v) -> str | None:
    """东财返回 '092500' 或 '09:25:00'，统一成 'HH:MM:SS'。"""
    if v in (None, "", "nan"):
        return None
    s = str(v).strip()
    if s.isdigit() and len(s) == 6:
        return f"{s[:2]}:{s[2:4]}:{s[4:6]}"
    return s
