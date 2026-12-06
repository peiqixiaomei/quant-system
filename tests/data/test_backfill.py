"""T5 回填离线测试：单股转换口径、复权因子推导、幂等 UPSERT、断点状态。"""
from __future__ import annotations

import pandas as pd
import pytest

from data.backfill import backfill as B
from data.collectors import schema
from data.pipeline.landing import Landing, connect, ensure_schema


# ---------------------------------------------------------------- build_rows 口径
def _raw(d, close, preclose, tradestatus="1", is_st="0", high=None, low=None,
         open_=None, pct="1.0", volume="1000", code="sh.600000"):
    high = close if high is None else high
    low = close if low is None else low
    open_ = close if open_ is None else open_
    return [d, code, str(open_), str(high), str(low), str(close),
            str(preclose), str(volume), "1500", "0.5", str(pct), tradestatus, is_st]


def test_build_rows_basic_mapping():
    raw = [
        _raw("2024-01-02", 5.9002, 5.9181, pct="-0.3021"),
        _raw("2024-01-03", 5.9360, 5.9002, pct="0.6061"),
    ]
    df = B.build_rows("600000.SH", raw, [])
    assert list(df.columns) == schema.DATASET_COLUMNS["stock_daily"] + ["as_of"]
    assert len(df) == 2
    r = df.iloc[0]
    assert r["code"] == "600000.SH"
    assert r["trade_date"] == "2024-01-02"
    assert r["close"] == pytest.approx(5.9002)
    assert r["pre_close"] == pytest.approx(5.9181)
    assert r["pct_chg"] == pytest.approx(-0.3021)
    assert r["turnover"] == pytest.approx(0.5)
    assert r["as_of"] == "2024-01-02 15:30:00"


def test_build_rows_skips_suspended():
    # 真停牌：tradestatus=0 且 volume 空/0 -> 丢弃
    raw = [
        _raw("2024-01-02", 5.9, 5.9, tradestatus="0", volume=""),
        _raw("2024-01-03", 5.9, 5.9, tradestatus="0", volume="0"),
    ]
    df = B.build_rows("600000.SH", raw, [])
    assert df.empty


def test_build_rows_keeps_tradestatus0_with_volume():
    # 回归 item 83：tradestatus=0 但 volume>0 是真成交，必须保留
    raw = [_raw("2024-01-02", 5.9, 5.8, tradestatus="0", volume="1000", pct="1.7241")]
    df = B.build_rows("600000.SH", raw, [])
    assert len(df) == 1
    assert df.iloc[0]["volume"] == pytest.approx(1000.0)
    assert df.iloc[0]["pct_chg"] == pytest.approx(1.7241)


def test_is_suspended_only_when_no_volume():
    assert B.is_suspended(_raw("2024-06-13", 1.79, 1.64, tradestatus="0", volume="")) is True
    assert B.is_suspended(_raw("2024-06-13", 1.79, 1.64, tradestatus="0", volume="0")) is True
    assert B.is_suspended(
        _raw("2024-06-13", 1.79, 1.64, tradestatus="0", volume="2621826")) is False
    # tradestatus=1 永不判停牌（即便 volume 为 0，交给上层质量检查）
    assert B.is_suspended(_raw("2024-06-13", 1.79, 1.64, tradestatus="1", volume="0")) is False


# 2024-06-13 实测：15 只 tradestatus=0，其中 11 只真停牌（volume 空/0）、4 只有成交。
# - 4 只成交行：OHLC / volume / pctChg 取自 item 76 补丁的备份 JSON（Baostock adjustflag=2）。
# - 11 只停牌行：取自 canonical 该日的内部缺口清单（这 11 只在 2024-06-13 无行，
#   且前后邻居跨月停牌）；原始响应未落盘，volume 空串按停牌行实测形态构造。
_20240613_SUSPENDED = (
    "000040.SZ", "000413.SZ", "000976.SZ", "002308.SZ", "002433.SZ", "300282.SZ",
    "300630.SZ", "300742.SZ", "300799.SZ", "600589.SH", "600671.SH",
)
_20240613_TRADED = {
    # code: (open, high, low, close, preclose, volume, pct)
    "002087.SZ": (0.17, 0.18, 0.16, 0.16, 0.17, "20061549", "-5.8824"),
    "600647.SH": (1.63, 1.80, 1.63, 1.79, 1.64, "2621826", "9.1463"),
    "600766.SH": (0.37, 0.39, 0.36, 0.36, 0.40, "8069162", "-10.0000"),
    "603133.SH": (0.30, 0.31, 0.29, 0.30, 0.30, "6181300", "0.0000"),
}


def test_build_rows_20240613_suspension_split():
    """item 83 回归：2024-06-13 的 15 只 tradestatus=0，11 只真停牌丢弃、4 只有成交保留。"""
    assert len(_20240613_SUSPENDED) + len(_20240613_TRADED) == 15

    def bs_code(code: str) -> str:
        return ("sz." if code.endswith(".SZ") else "sh.") + code[:6]

    got = []
    for code in _20240613_SUSPENDED:
        row = _raw("2024-06-13", 5.0, 5.0, tradestatus="0", volume="", code=bs_code(code))
        if len(B.build_rows(code, [row], [])):
            got.append(code)
    for code, (o, h, low, c, pre, vol, pct) in _20240613_TRADED.items():
        row = _raw("2024-06-13", c, pre, tradestatus="0", volume=vol, pct=pct,
                   high=h, low=low, open_=o, code=bs_code(code))
        df = B.build_rows(code, [row], [])
        assert len(df) == 1, code
        got.append(code)
        r = df.iloc[0]
        assert r["code"] == code
        assert r["trade_date"] == "2024-06-13"
        assert r["close"] == pytest.approx(c)
        assert r["volume"] == pytest.approx(float(vol))
        assert r["pct_chg"] == pytest.approx(float(pct))
        assert r["as_of"] == "2024-06-13 15:30:00"

    assert sorted(got) == sorted(_20240613_TRADED)
    assert len(got) == 4

    # 涨停/跌停标记：600647 收盘 1.79、涨停价 1.64×1.1=1.804（两位 1.80），
    # 收盘/最高都在 0.011 容差内 -> 涨停；600766 收盘 0.36 = 最低，跌停成立。
    up = B.build_rows("600647.SH", [_raw("2024-06-13", 1.79, 1.64, tradestatus="0",
                                         volume="2621826", pct="9.1463",
                                         high=1.80, low=1.63, open_=1.63)], [])
    assert up.iloc[0]["is_limit_up"] == 1
    down = B.build_rows("600766.SH", [_raw("2024-06-13", 0.36, 0.40, tradestatus="0",
                                           volume="8069162", pct="-10.0",
                                           high=0.39, low=0.36, open_=0.37)], [])
    assert down.iloc[0]["is_limit_down"] == 1


def test_build_rows_preclose_fallback_to_prev_close():
    # 第一行 preclose 空 -> 用上一日 close（首行无上一日 -> None）
    raw = [
        _raw("2024-01-02", 5.90, ""),
        _raw("2024-01-03", 6.00, ""),
    ]
    df = B.build_rows("600000.SH", raw, [])
    assert pd.isna(df.iloc[0]["pre_close"]) or df.iloc[0]["pre_close"] is None
    assert df.iloc[1]["pre_close"] == pytest.approx(5.90)


def test_build_rows_pct_fallback_when_missing():
    # pctChg 空 -> 按 close/pre_close-1 计算
    raw = [_raw("2024-01-02", 11.0, 10.0, pct="")]
    df = B.build_rows("600000.SH", raw, [])
    assert df.iloc[0]["pct_chg"] == pytest.approx(10.0)


def test_build_rows_adj_factor_from_fore_factor():
    # 事件：2024-01-01 fore=0.9；2024-06-01 fore=0.95
    events = [
        ["sh.600000", "2024-01-01", "0.9", "0.9", "0.9"],
        ["sh.600000", "2024-06-01", "0.95", "0.95", "0.95"],
    ]
    raw = [_raw("2024-03-01", 10.0, 9.9), _raw("2024-07-01", 10.0, 9.9)]
    df = B.build_rows("600000.SH", raw, events)
    assert df.iloc[0]["adj_factor"] == pytest.approx(0.9)
    assert df.iloc[1]["adj_factor"] == pytest.approx(0.95)


def test_build_rows_adj_factor_uses_event_before_range():
    # 回归：区间首日之前的最近事件决定首段 adj_factor（曾因从 start 起拉漏掉区间前事件而为 NULL）
    events = [
        ["sh.600000", "2020-07-23", "0.771461", "10.312133", "10.312133"],
        ["sh.600000", "2021-07-21", "0.810399", "10.832619", "10.832619"],
    ]
    raw = [_raw("2020-09-30", 7.2440, 7.2440), _raw("2021-08-01", 7.0, 7.0)]
    df = B.build_rows("600000.SH", raw, events)
    assert df.iloc[0]["adj_factor"] == pytest.approx(0.771461)
    assert df.iloc[1]["adj_factor"] == pytest.approx(0.810399)


def test_build_rows_limit_up_requires_close_eq_high():
    # 主板 10%：10.00 -> 11.00 涨停；收盘=最高=涨停价
    raw = [_raw("2024-01-02", 11.0, 10.0, high=11.0, low=10.5, pct="10.0")]
    df = B.build_rows("600000.SH", raw, [])
    assert df.iloc[0]["is_limit_up"] == 1
    # 盘中开过板（high > close）不算
    raw2 = [_raw("2024-01-03", 11.0, 10.0, high=11.2, low=10.5, pct="10.0")]
    df2 = B.build_rows("600000.SH", raw2, [])
    assert df2.iloc[0]["is_limit_up"] == 0


def test_build_rows_st_uses_5pct_band():
    # 主板 ST：10.00 -> 10.50 涨停（5%）
    raw = [_raw("2024-01-02", 10.5, 10.0, is_st="1", high=10.5, low=10.0, pct="5.0")]
    df = B.build_rows("600000.SH", raw, [])
    assert df.iloc[0]["is_limit_up"] == 1


# ---------------------------------------------------------------- amount 前值守卫
def _amount_row(d, amount, volume, close=5.9):
    r = _raw(d, close, close, volume=str(volume))
    r[8] = str(amount)  # amount 下标
    return r


def test_amount_prev_value_flags_equal_amount_diff_volume():
    raw = [
        _amount_row("2024-01-02", 1500, 1000),
        _amount_row("2024-01-03", 1500, 1200),   # amount 相同、volume 不同 -> 可疑
    ]
    df = B.build_rows("600000.SH", raw, [])
    suspects = B.amount_prev_value_suspects(df)
    assert suspects["trade_date"].tolist() == ["2024-01-03"]


def test_amount_prev_value_ignores_equal_amount_equal_volume():
    # amount 与 volume 都相等（极端低流动性 / 停牌前后）-> 不告警
    raw = [
        _amount_row("2024-01-02", 1500, 1000),
        _amount_row("2024-01-03", 1500, 1000),
    ]
    df = B.build_rows("600000.SH", raw, [])
    assert B.amount_prev_value_suspects(df).empty


def test_amount_prev_value_ignores_changing_amount():
    raw = [
        _amount_row("2024-01-02", 1500, 1000),
        _amount_row("2024-01-03", 1800, 1200),
    ]
    df = B.build_rows("600000.SH", raw, [])
    assert B.amount_prev_value_suspects(df).empty


def _row_dict(d, amount, volume):
    return {"code": "600000.SH", "trade_date": d, "open": 5.9, "high": 5.9,
            "low": 5.9, "close": 5.9, "pre_close": 5.9, "volume": volume,
            "amount": amount, "pct_chg": 0.0, "turnover": 0.5, "adj_factor": 1.0,
            "is_limit_up": 0, "is_limit_down": 0, "is_st": 0,
            "as_of": f"{d} 15:30:00"}


def test_count_amount_prev_value_on_db(con):
    rows = [
        _row_dict("2024-01-02", amount=1500.0, volume=1000),
        _row_dict("2024-01-03", amount=1500.0, volume=1200),
        _row_dict("2024-01-04", amount=1500.0, volume=1200),  # volume 也等 -> 不计
    ]
    Landing(con).write(pd.DataFrame(rows), "stock_daily")
    assert B.count_amount_prev_value(con) == 1


# ---------------------------------------------------------------- 幂等与断点
@pytest.fixture()
def con(tmp_path):
    c = connect(tmp_path / "t.db")
    ensure_schema(c)
    B.ensure_aux(c)
    yield c
    c.close()


def _df():
    raw = [_raw("2024-01-02", 5.9002, 5.9181, pct="-0.3")]
    return B.build_rows("600000.SH", raw, [])


def test_landing_writes_per_row_as_of(con):
    Landing(con).write(_df(), "stock_daily")
    as_of = con.execute("SELECT as_of FROM stock_daily WHERE code='600000.SH'").fetchone()[0]
    assert as_of == "2024-01-02 15:30:00"


def test_rerun_is_idempotent(con):
    lander = Landing(con)
    lander.write(_df(), "stock_daily")
    lander.write(_df(), "stock_daily")
    assert con.execute("SELECT COUNT(*) FROM stock_daily").fetchone()[0] == 1


def test_resume_skips_done_codes(con):
    B.mark(con, "600000.SH", "done", 1, 0.1, None)
    assert "600000.SH" in B.load_done(con)
    assert "000001.SZ" not in B.load_done(con)


def test_mark_failed_records_error(con):
    B.mark(con, "600000.SH", "failed", 0, 0.2, "timeout")
    row = con.execute("SELECT status,error FROM backfill_state WHERE code='600000.SH'").fetchone()
    assert row[0] == "failed"
    assert "timeout" in row[1]


# ---------------------------------------------------------------- is_st 落库（v0.3）
def test_build_rows_writes_is_st():
    raw = [
        _raw("2024-01-02", 5.9, 5.9, is_st="0"),
        _raw("2024-01-03", 5.9, 5.9, is_st="1"),
    ]
    df = B.build_rows("600000.SH", raw, [])
    assert "is_st" in df.columns
    assert df["is_st"].tolist() == [0, 1]


class _FakeCollector:
    """只实现 restamp 用到的三个方法。"""

    def __init__(self, st_map, hist_map=None):
        self.st_map = st_map
        self.hist_map = hist_map or {}

    def st_flags(self, code, start, end):
        return [["2024-01-02", "1", "0"], ["2024-01-03", "1", "1"]]

    def history_range(self, code, start, end, *, adjustflag="2"):
        return self.hist_map.get(code, [])

    def adjust_events(self, code, start, end):
        return []


def _seed(con, code="600000.SH"):
    df = B.build_rows(code, [
        _raw("2024-01-02", 5.90, 5.91, is_st="0"),
        _raw("2024-01-03", 5.95, 5.90, is_st="0"),
    ], [])
    Landing(con).write(df, "stock_daily")
    return df


def test_restamp_st_updates_only_is_st(con):
    _seed(con)
    before = [tuple(r) for r in con.execute(
        "SELECT open,high,low,close,pre_close,volume,amount,pct_chg,turnover,"
        "adj_factor,is_limit_up,is_limit_down,as_of FROM stock_daily "
        "WHERE code='600000.SH' ORDER BY trade_date")]
    # 让 is_st 初始为 0，验证被改成逐日值
    assert [tuple(r) for r in con.execute("SELECT is_st FROM stock_daily")] == [(0,), (0,)]
    res = B.restamp_st(["600000.SH"], db=_db_path(con),
                       collector=_FakeCollector({}), verify_codes=[])
    assert res["aborted"] is False and res["updated_rows"] == 2
    assert [tuple(r) for r in con.execute(
        "SELECT is_st FROM stock_daily ORDER BY trade_date")] == [(0,), (1,)]
    after = [tuple(r) for r in con.execute(
        "SELECT open,high,low,close,pre_close,volume,amount,pct_chg,turnover,"
        "adj_factor,is_limit_up,is_limit_down,as_of FROM stock_daily "
        "WHERE code='600000.SH' ORDER BY trade_date")]
    assert before == after


def test_restamp_verify_detects_field_drift(con):
    _seed(con)
    # 重采返回的收盘价与库中不同 -> 必须判 diff 并中止
    raw = [_raw("2024-01-02", 9.99, 5.91, is_st="0"),
           _raw("2024-01-03", 5.95, 5.90, is_st="1")]
    res = B.restamp_st(["600000.SH"], db=_db_path(con),
                       collector=_FakeCollector({}, {"600000.SH": raw}))
    assert res["aborted"] is True
    assert res["verified"][0]["status"] == "diff"
    assert any(d["column"] == "close" for d in res["verified"][0]["diffs"])
    # 中止后不得覆盖任何行
    assert [tuple(r) for r in con.execute("SELECT is_st FROM stock_daily")] == [(0,), (0,)]


def test_restamp_verify_clean_passes(con):
    _seed(con)
    raw = [_raw("2024-01-02", 5.90, 5.91, is_st="0"),
           _raw("2024-01-03", 5.95, 5.90, is_st="1")]
    res = B.restamp_st(["600000.SH"], db=_db_path(con),
                       collector=_FakeCollector({}, {"600000.SH": raw}))
    assert res["verified"][0]["status"] == "ok"
    assert res["verified"][0]["diffs"] == []


def _db_path(con):
    for r in con.execute("PRAGMA database_list"):
        if r[1] == "main":
            return r[2]
    raise AssertionError("no main db")
