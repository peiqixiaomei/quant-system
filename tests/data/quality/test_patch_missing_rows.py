"""patch_missing_rows：2024-06-13 缺 4 行补丁（离线，构造原始行/小库，不联网）。"""
from __future__ import annotations

import sqlite3

import pandas as pd
import pytest

from data.quality import patch_missing_rows as P

from .conftest import insert_rows, stock_row


def raw(day, close, pre, volume, tradestatus="1", pct="0.000000", code="sz.002087",
        open_=None, high=None, low=None):
    open_ = close if open_ is None else open_
    high = close if high is None else high
    low = close if low is None else low
    return [day, code, str(open_), str(high), str(low), str(close), str(pre),
            str(volume), "1000000.00", "1.0", pct, tradestatus, "0"]


EVENTS = [["sz.002087", "2022-08-26", "1.000000", "2.364799", "2.364799"]]


# ---------------------------------------------------------------- 纯函数
def test_has_quote_rejects_true_suspension():
    """tradestatus=0 且 volume 空 = 真停牌，不补。"""
    assert not P.has_quote(raw("2024-06-13", 0.16, 0.17, "", tradestatus="0"))
    assert not P.has_quote(raw("2024-06-13", 0.16, 0.17, 0, tradestatus="0"))


def test_has_quote_accepts_suspended_flag_with_trades():
    """tradestatus=0 但 volume>0 且有 close：这才是本补丁要补的行。"""
    assert P.has_quote(raw("2024-06-13", 0.16, 0.17, 20061549, tradestatus="0"))


def test_unfilter_suspended_only_touches_target_day():
    rows = [raw("2024-06-12", 0.17, 0.17, 22950759),
            raw("2024-06-13", 0.16, 0.17, 20061549, tradestatus="0"),
            raw("2024-06-14", 0.16, 0.16, 31468992)]
    out = P.unfilter_suspended(rows, "2024-06-13")
    assert [r[11] for r in out] == ["1", "1", "1"]
    assert rows[1][11] == "0"  # 入参未被修改


def test_find_day_row():
    rows = [raw("2024-06-12", 0.17, 0.17, 1), raw("2024-06-13", 0.16, 0.17, 1)]
    assert P.find_day_row(rows, "2024-06-13")[0] == "2024-06-13"
    assert P.find_day_row(rows, "2024-06-14") is None


# ---------------------------------------------------------------- 计划校验
def _raw_by_code(**overrides):
    """4 只的最小原始行集：06-12 / 06-13 / 06-14。"""
    base = {}
    specs = {
        "002087.SZ": (0.17, 0.17, 0.16, 0.17, 0.16, 0.16),
        "600647.SH": (1.64, 1.66, 1.79, 1.64, 1.93, 1.79),
        "600766.SH": (0.40, 0.44, 0.36, 0.40, 0.34, 0.36),
        "603133.SH": (0.30, 0.32, 0.30, 0.30, 0.31, 0.30),
    }
    for code, (c12, p12, c13, p13, c14, p14) in specs.items():
        suffix = code.split(".")[1].lower()
        bs = f"{suffix}.{code.split('.')[0]}"
        base[code] = [
            raw("2024-06-12", c12, p12, 1000, code=bs),
            raw("2024-06-13", c13, p13, 1000, tradestatus="0", code=bs),
            raw("2024-06-14", c14, p14, 1000, code=bs),
        ]
    base.update(overrides)
    return base


def _events_by_code():
    out = {}
    for code in P.TARGET_CODES:
        suffix = code.split(".")[1].lower()
        out[code] = [[f"{suffix}.{code.split('.')[0]}", "2022-08-26",
                      "1.000000", "2.364799", "2.364799"]]
    return out


def _neighbors():
    return {code: {"prev_close": None, "prev_adj": 1.0, "next_adj": 1.0}
            for code in P.TARGET_CODES}


def test_build_plan_produces_four_rows():
    prev_close = {"002087.SZ": 0.17, "600647.SH": 1.64,
                  "600766.SH": 0.40, "603133.SH": 0.30}
    nb = {code: {"prev_close": prev_close[code], "prev_adj": 1.0, "next_adj": 1.0}
          for code in P.TARGET_CODES}
    plan = P.build_plan(_raw_by_code(), _events_by_code(), nb)
    assert plan.rows is not None
    assert len(plan.rows) == 4
    assert set(plan.rows["code"]) == set(P.TARGET_CODES)
    assert set(plan.rows["trade_date"]) == {P.TARGET_DATE}
    assert all(plan.rows["adj_factor"] == 1.0)
    got = dict(zip(plan.rows["code"], plan.rows["close"]))
    assert got["600647.SH"] == 1.79


def test_build_plan_aborts_when_true_suspension():
    rows = _raw_by_code()
    rows["600766.SH"][1] = raw("2024-06-13", 0.36, 0.40, "", tradestatus="0",
                               code="sh.600766")
    with pytest.raises(P.PatchAbort, match="真停牌"):
        P.build_plan(rows, _events_by_code(), _neighbors())


def test_build_plan_aborts_on_adj_factor_change():
    """当日 adj_factor 与前后不一致 = G2 场景，必须另案，不能硬补。"""
    nb = _neighbors()
    nb["002087.SZ"] = {"prev_close": 0.17, "prev_adj": 0.99098, "next_adj": 1.0}
    with pytest.raises(P.PatchAbort, match="G2"):
        P.build_plan(_raw_by_code(), _events_by_code(), nb)


def test_build_plan_aborts_on_pre_close_break():
    nb = _neighbors()
    nb["600647.SH"] = {"prev_close": 1.60, "prev_adj": 1.0, "next_adj": 1.0}
    with pytest.raises(P.PatchAbort, match="pre_close"):
        P.build_plan(_raw_by_code(), _events_by_code(), nb)


# ---------------------------------------------------------------- 库快照/写库
def test_snapshot_records_target_absence(con):
    insert_rows(con, [stock_row(code=c, trade_date="2024-06-12", close=1.0,
                                pre_close=1.0) for c in P.TARGET_CODES])
    snap = P.snapshot(con)
    assert snap["total_rows"] == 4
    for code in P.TARGET_CODES:
        assert snap["per_code"][code]["target_present"] == 0
        assert snap["neighbors"][code]["prev_close"] == 1.0


def test_apply_then_verify_is_idempotent_in_count(tmp_path):
    """写入 4 行后总数 +4，06-14 pre_close 与补入 close 逐位相等。"""
    db = tmp_path / "q.db"
    con = sqlite3.connect(str(db))
    con.row_factory = sqlite3.Row
    from data.pipeline.landing import ensure_schema
    ensure_schema(con)
    insert_rows(con, [
        stock_row(code=c, trade_date="2024-06-12", close=p, pre_close=p)
        for c, p in (("002087.SZ", 0.17), ("600647.SH", 1.64),
                     ("600766.SH", 0.40), ("603133.SH", 0.30))
    ])
    insert_rows(con, [
        stock_row(code=c, trade_date="2024-06-14", close=close, pre_close=pre)
        for c, close, pre in (("002087.SZ", 0.16, 0.16), ("600647.SH", 1.93, 1.79),
                              ("600766.SH", 0.34, 0.36), ("603133.SH", 0.31, 0.30))
    ])
    insert_rows(con, [
        stock_row(code=c, trade_date="2024-06-17", close=close, pre_close=pre)
        for c, close, pre in (("002087.SZ", 0.18, 0.16), ("600647.SH", 1.96, 1.93),
                              ("600766.SH", 0.36, 0.34), ("603133.SH", 0.32, 0.31))
    ])
    before = P.snapshot(con)
    con.close()

    rows = pd.DataFrame([
        {"code": c, "trade_date": P.TARGET_DATE, "open": p, "high": p, "low": p,
         "close": p, "pre_close": p, "volume": 1000, "amount": 1000.0,
         "pct_chg": 0.0, "turnover": 1.0, "adj_factor": 1.0,
         "is_limit_up": 0, "is_limit_down": 0, "is_st": 0,
         "as_of": "2024-06-13 15:30:00"}
        for c, p in (("002087.SZ", 0.16), ("600647.SH", 1.79),
                     ("600766.SH", 0.36), ("603133.SH", 0.30))
    ])
    written = P.apply_plan(db, rows)
    assert written == 4
    after = P.verify_after(db, before)
    assert after["delta"] == 4
    for code in P.TARGET_CODES:
        assert after["rows"][code]["chain_ok"] is True
