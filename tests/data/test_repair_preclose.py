"""除权日 adj_factor 晚标一天：回填重定基 + repair 工具回归测试（离线）。"""
from __future__ import annotations

import sqlite3

import pytest

from data.backfill import backfill as B
from data.pipeline.landing import connect, ensure_schema
from data.quality import repair_preclose as R


# ---------------------------------------------------------------- 夹具
def _raw(d, o, h, low, c, pre, pct, tradestatus="1", is_st="0"):
    return [d, "sz.000001", str(o), str(h), str(low), str(c), str(pre),
            "1000", "1500", "0.5", str(pct), tradestatus, is_st]


def _events(*pairs):
    return [["sz.000001", d, str(f), "1", "1"] for d, f in pairs]


# 中间行是除权日，源端因子晚标一天：
# 当日 OHLC 已按新基准（×k 后的值），adj 仍是旧值；pre_close 是交易所除权调整价
# = prev_close × adj_t / adj_next（与 000981.SZ 2022-02-25 同形态）。
NORMAL = _raw("2022-03-28", 10.0, 10.5, 9.8, 10.0, 10.0, "0.0")
EXDATE = _raw("2022-03-29", 5.0, 5.2, 4.9, 5.0, 8.33333333, "-4.7619")
AFTER = _raw("2022-03-30", 5.1, 5.3, 5.0, 5.1, 6.0, "2.0")
EVENTS_LATE = _events(("2021-06-01", "0.5"), ("2022-03-30", "0.6"))


def test_backfill_rebases_exdate_late_factor():
    df = B.build_rows("000001.SZ", [NORMAL, EXDATE, AFTER], EVENTS_LATE)
    r = df.iloc[1]
    # k = 0.6/0.5 = 1.2：OHLC 与 pre_close 全部 ×1.2，adj 取次日值
    assert r["open"] == pytest.approx(6.0)
    assert r["high"] == pytest.approx(6.24)
    assert r["low"] == pytest.approx(5.88)
    assert r["close"] == pytest.approx(6.0)
    assert r["pre_close"] == pytest.approx(10.0)
    assert r["adj_factor"] == pytest.approx(0.6)
    # pct 保持不变
    assert r["pct_chg"] == pytest.approx(-4.7619)
    # 前向衔接：pre_close == 上一行 close；后向衔接：close == 次日 pre_close
    assert r["pre_close"] == pytest.approx(df.iloc[0]["close"])
    assert r["close"] == pytest.approx(df.iloc[2]["pre_close"])
    # 非除权行不动
    assert df.iloc[0]["close"] == pytest.approx(10.0)
    assert df.iloc[0]["adj_factor"] == pytest.approx(0.5)


def test_backfill_leaves_normal_exdate_untouched():
    # 正常除权日：adj 当天已切到新值，pre_close 是换算后的值 -> 不得改写
    events = _events(("2021-06-01", "0.5"), ("2022-03-29", "0.6"))
    exdate = _raw("2022-03-29", 5.0, 5.2, 4.9, 5.0, 12.0, "-16.6667")
    df = B.build_rows("000001.SZ", [NORMAL, exdate], events)
    r = df.iloc[1]
    assert r["open"] == pytest.approx(5.0)
    assert r["close"] == pytest.approx(5.0)
    assert r["pre_close"] == pytest.approx(12.0)
    assert r["adj_factor"] == pytest.approx(0.6)
    assert r["pct_chg"] == pytest.approx(-16.6667)


def test_rebase_is_pure():
    rows = [NORMAL, EXDATE, AFTER]
    a = B.build_rows("000001.SZ", rows, EVENTS_LATE)
    b = B.build_rows("000001.SZ", rows, EVENTS_LATE)
    assert a.equals(b)
    k1 = B.rebase_k(EVENTS_LATE, "2022-03-29", 10.0, 8.33333333)
    k2 = B.rebase_k(EVENTS_LATE, "2022-03-29", 10.0, 8.33333333)
    assert k1 is not None and k1 == k2


def test_rebase_k_requires_ratio_match():
    # pre_close 偏离且不满足比率 -> 不命中（保留源值）
    assert B.rebase_k(EVENTS_LATE, "2022-03-29", 10.0, 9.0) is None
    # pre_close 与 prev_close 一致（因子没晚标）-> 不命中
    assert B.rebase_k(EVENTS_LATE, "2022-03-29", 10.0, 10.0) is None
    # prev_adj 与 adj_t 不同（因子当天已切）-> 不命中
    assert B.rebase_k(EVENTS_LATE, "2022-03-29", 10.0, 10.0, prev_adj=0.4) is None


# ---------------------------------------------------------------- repair 工具
@pytest.fixture()
def db_with_rows(tmp_path):
    path = tmp_path / "repair.db"
    con = connect(path)
    ensure_schema(con)
    # 写回「修复前」形态：除权行仍是旧基准
    con.execute(
        "INSERT INTO stock_daily(code,trade_date,open,high,low,close,pre_close,pct_chg,"
        "adj_factor,volume,as_of) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ("000001.SZ", "2022-03-28", 10.0, 10.5, 9.8, 10.0, 10.0, 0.0, 0.5, 1000,
         "2022-03-28 15:30:00"),
    )
    con.execute(
        "INSERT INTO stock_daily(code,trade_date,open,high,low,close,pre_close,pct_chg,"
        "adj_factor,volume,as_of) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ("000001.SZ", "2022-03-29", 5.0, 5.2, 4.9, 5.0, 8.33333333, -4.7619, 0.5, 1000,
         "2022-03-29 15:30:00"),
    )
    con.execute(
        "INSERT INTO stock_daily(code,trade_date,open,high,low,close,pre_close,pct_chg,"
        "adj_factor,volume,as_of) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ("000001.SZ", "2022-03-30", 5.1, 5.3, 5.0, 5.1, 5.0, 2.0, 0.6, 1000,
         "2022-03-30 15:30:00"),
    )
    con.commit()
    con.close()
    return path


def test_repair_scan_hits_one_row(db_with_rows):
    con = sqlite3.connect(f"file:{db_with_rows.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        hits, warns = R.scan(con)
    finally:
        con.close()
    assert len(hits) == 1
    assert warns == []
    h = hits[0]
    assert h["trade_date"] == "2022-03-29"
    assert h["new"]["adj_factor"] == pytest.approx(0.6)
    assert h["new"]["close"] == pytest.approx(6.0)
    assert h["new"]["pre_close"] == pytest.approx(10.0)


def test_repair_dry_run_writes_nothing(db_with_rows, capsys):
    rc = R.main(["--db", str(db_with_rows)])
    assert rc == 0
    assert "dry-run" in capsys.readouterr().out
    con = sqlite3.connect(str(db_with_rows))
    try:
        row = con.execute(
            "SELECT close, pre_close, adj_factor FROM stock_daily "
            "WHERE code='000001.SZ' AND trade_date='2022-03-29'").fetchone()
    finally:
        con.close()
    assert row == (5.0, 8.33333333, 0.5)  # 未写库


def test_repair_apply_rebases_row(db_with_rows):
    rc = R.main(["--db", str(db_with_rows), "--apply"])
    assert rc == 0
    con = sqlite3.connect(str(db_with_rows))
    try:
        row = con.execute(
            "SELECT open, high, low, close, pre_close, pct_chg, adj_factor "
            "FROM stock_daily WHERE code='000001.SZ' AND trade_date='2022-03-29'").fetchone()
    finally:
        con.close()
    assert row[3] == pytest.approx(6.0)
    assert row[4] == pytest.approx(10.0)
    assert row[5] == pytest.approx(-4.7619)  # pct 不变
    assert row[6] == pytest.approx(0.6)
