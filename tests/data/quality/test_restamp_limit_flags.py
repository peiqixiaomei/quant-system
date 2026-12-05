"""restamp_limit_flags：按当前 band 重算 is_limit_up/down（离线，构造小库）。"""
from __future__ import annotations

import json
import sqlite3

import pytest

from data.quality import restamp_limit_flags as R

from .conftest import insert_rows, stock_row


def _row(con, code, d):
    return dict(con.execute(
        "SELECT * FROM stock_daily WHERE code=? AND trade_date=?", (code, d)).fetchone())


# ---------------------------------------------------------------- 判据：逐行 is_st+date
def test_sz_main_st_band_switches_at_break_date(con):
    """深市主板 ST：07-03 封 5% 应标 1；07-06 同一价位按 10% 不标。

    两行 close 都 = pre_close*1.05（07-03 用 10.00 -> 10.50；07-06 用 20.00 -> 21.00），
    07-03 封在 5% 上限、07-06 只到 10% 上限的一半。逐行取 is_st+trade_date 才能分开。
    """
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2026-07-03", pre_close=10.00,
                  open_=10.20, high=10.50, low=10.10, close=10.50, is_st=1,
                  is_limit_up=0, is_limit_down=0),
        stock_row(code="000001.SZ", trade_date="2026-07-06", pre_close=20.00,
                  open_=20.50, high=21.00, low=20.40, close=21.00, is_st=1,
                  is_limit_up=0, is_limit_down=0),
    ])
    R.apply_fix(con, R.scan(con)["changed"])
    assert _row(con, "000001.SZ", "2026-07-03")["is_limit_up"] == 1
    assert _row(con, "000001.SZ", "2026-07-06")["is_limit_up"] == 0


def test_other_columns_untouched(con):
    """原本标错的行纠正后，除两列外所有列逐位不变。"""
    original = stock_row(code="000010.SZ", trade_date="2026-08-03", pre_close=1.58,
                         open_=1.60, high=1.66, low=1.58, close=1.66, is_st=1,
                         pct_chg=5.0633, adj_factor=1.0,
                         is_limit_up=1, is_limit_down=0)
    insert_rows(con, [original])
    before = _row(con, "000010.SZ", "2026-08-03")

    result = R.scan(con)
    assert len(result["changed"]) == 1
    R.apply_fix(con, result["changed"])
    after = _row(con, "000010.SZ", "2026-08-03")

    assert after["is_limit_up"] == 0          # 10% 上限 1.74，未封板 -> 撤标
    assert after["is_limit_down"] == 0
    for col in ("pre_close", "pct_chg", "adj_factor", "open", "high", "low", "close",
                "volume", "amount", "turnover", "is_st", "as_of"):
        assert after[col] == before[col], col


def test_sh_main_board_st_band_switches_at_break_date(con):
    """沪市主板 ST 与深市同断点（#38）：07-03 封 5% 标 1；07-06 同一价位按 10% 不标。

    两行 close 都 = pre_close*1.05（07-03 用 10.00 -> 10.50；07-06 用 20.00 -> 21.00），
    07-03 封在 5% 上限、07-06 只到 10% 上限的一半。
    """
    insert_rows(con, [
        stock_row(code="600001.SH", trade_date="2026-07-03", pre_close=10.00,
                  open_=10.20, high=10.50, low=10.10, close=10.50, is_st=1,
                  is_limit_up=0, is_limit_down=0),
        stock_row(code="600001.SH", trade_date="2026-07-06", pre_close=20.00,
                  open_=20.50, high=21.00, low=20.40, close=21.00, is_st=1,
                  is_limit_up=0, is_limit_down=0),
    ])
    R.apply_fix(con, R.scan(con)["changed"])
    assert _row(con, "600001.SH", "2026-07-03")["is_limit_up"] == 1
    assert _row(con, "600001.SH", "2026-07-06")["is_limit_up"] == 0


def test_dry_run_does_not_write(db_path, capsys):
    """dry-run 跑完库内容不变。"""
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    insert_rows(con, [stock_row(code="000010.SZ", trade_date="2026-08-03",
                                pre_close=1.58, close=1.66, high=1.66, low=1.58,
                                is_st=1, is_limit_up=1)])
    before = {tuple(r) for r in con.execute("SELECT * FROM stock_daily")}
    con.close()

    rc = R.main(["--db", str(db_path), "--json"])
    assert rc == 0
    con = sqlite3.connect(str(db_path))
    after = {tuple(r) for r in con.execute("SELECT * FROM stock_daily")}
    con.close()
    assert after == before
    payload = json.loads(capsys.readouterr().out)
    assert payload["stats"]["changed_rows"] == 1


def test_apply_writes_only_changed_rows(con):
    """值不变的行走 UPDATE 分支之外的早退，apply 只写变化的行。"""
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2026-12-01", pre_close=9.0, close=9.0,
                  open_=9.0, high=9.0, low=9.0, is_limit_up=0, is_limit_down=0),
        stock_row(code="000010.SZ", trade_date="2026-08-03", pre_close=1.58, close=1.66,
                  open_=1.60, high=1.66, low=1.58, is_st=1, is_limit_up=1),
    ])
    result = R.scan(con)
    assert {c["code"] for c in result["changed"]} == {"000010.SZ"}
    assert R.apply_fix(con, result["changed"]) == 1


def test_suspended_rows_are_not_touched(con):
    """停牌行（volume=0）不可判定，不参与重算、不被撤标。"""
    insert_rows(con, [
        stock_row(code="000010.SZ", trade_date="2026-08-03", pre_close=1.58, close=1.66,
                  open_=1.60, high=1.66, low=1.58, is_st=1, is_limit_up=1),
        stock_row(code="000010.SZ", trade_date="2026-08-04", pre_close=1.66, close=1.66,
                  open_=1.66, high=1.66, low=1.66, volume=0, is_st=1, is_limit_up=1),
    ])
    result = R.scan(con)
    assert result["scanned"] == 1
    assert [c["trade_date"] for c in result["changed"]] == ["2026-08-03"]


def test_codes_filter(con):
    insert_rows(con, [
        stock_row(code="000010.SZ", trade_date="2026-08-03", pre_close=1.58, close=1.66,
                  open_=1.60, high=1.66, low=1.58, is_st=1, is_limit_up=1),
        stock_row(code="002630.SZ", trade_date="2026-08-03", pre_close=1.81, close=1.73,
                  open_=1.82, high=1.83, low=1.71, is_st=1, is_limit_down=1),
    ])
    result = R.scan(con, ["002630.SZ"])
    assert result["scanned"] == 1
    assert {c["code"] for c in result["changed"]} == {"002630.SZ"}


def test_summary_splits_before_and_after_break(con):
    insert_rows(con, [
        stock_row(code="000010.SZ", trade_date="2026-07-03", pre_close=10.0, close=10.5,
                  open_=10.2, high=10.5, low=10.1, is_st=1, is_limit_up=0),
        stock_row(code="000010.SZ", trade_date="2026-08-03", pre_close=1.58, close=1.66,
                  open_=1.60, high=1.66, low=1.58, is_st=1, is_limit_up=1),
    ])
    st = R.scan(con)["stats"]
    assert st["changed_rows"] == 2
    assert st["before_break_date_rows"] == 1
    assert st["after_break_date_rows"] == 1


@pytest.mark.parametrize("code,is_st,date,expect", [
    ("300001.SZ", 1, "2026-08-03", 20.0),
    ("688001.SH", 1, "2026-08-03", 20.0),
    ("920001.BJ", 1, "2026-08-03", 30.0),
])
def test_band_delegates_to_limits(code, is_st, date, expect):
    from data.limits import limit_band_pct
    assert limit_band_pct(code, bool(is_st), date) == expect
