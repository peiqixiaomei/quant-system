"""增量补口单测：缺口识别、连续区间切分、只补不覆盖、停牌记账、源结果落库口径。

不触网：用假的 sources 模块替换 SR 的函数。
"""
from __future__ import annotations

import pytest

from data.ingest import ingest as I
from data.ingest import sources as SR
from data.migrate import schema as S


# ---------------------------------------------------------------- pure helpers

def test_ranges_by_index_contiguous():
    days = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]
    assert I.ranges_by_index(days, ["2026-12-01", "2026-12-02"]) == [
        ("2026-12-01", "2026-12-02")]
    assert I.ranges_by_index(days, ["2026-12-01", "2026-12-03"]) == [
        ("2026-12-01", "2026-12-01"), ("2026-12-03", "2026-12-03")]
    assert I.ranges_by_index(days, []) == []


@pytest.fixture()
def db(tmp_path):
    c = S.connect(tmp_path / "q.db")
    S.ensure_schema(c)
    c.executemany(
        "INSERT INTO stock_daily(code,trade_date,open,high,low,close,pre_close,pct_chg,"
        "volume,amount,turnover,adj_factor,is_limit_up,is_limit_down,as_of)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [("600000.SH", d, 10, 10, 10, 10, None, None, 100, 1000, None, None, 0, 0,
          f"{d} 15:30:00") for d in ("2026-12-01", "2026-12-04")])
    c.commit()
    yield c
    c.close()


def test_find_gaps_only_inside_owned_range(db):
    days = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07"]
    gaps = I.find_gaps(db, days)
    # 12-02/12-03 在存续区间内 -> 缺口；12-07 在末尾且未开 extend_tail -> 不算
    assert gaps == {"600000.SH": ["2026-12-02", "2026-12-03"]}


def test_find_gaps_extend_tail(db):
    days = ["2026-12-01", "2026-12-02", "2026-12-07"]
    gaps = I.find_gaps(db, days, extend_tail=True)
    assert gaps == {"600000.SH": ["2026-12-02", "2026-12-07"]}


def test_suspended_pairs_not_reported_as_gaps(db):
    I.mark_suspended(db, [("600000.SH", "2026-12-02")])
    gaps = I.find_gaps(db, ["2026-12-01", "2026-12-02", "2026-12-04"])
    assert gaps == {}


# ---------------------------------------------------------------- fetch merge logic

def test_fetch_code_merges_and_detects_suspension(monkeypatch):
    def fake_sina(code, s, e):
        return [{"code": code, "trade_date": "2026-12-02", "open": 10, "high": 10,
                 "low": 10, "close": 10, "volume": 100, "amount": 1000,
                 "turnover": 0.5, "adj_factor": None}]

    def fake_bs(code, s, e):
        rows = [{"code": code, "trade_date": "2026-12-02", "open": 10, "high": 10,
                 "low": 10, "close": 10, "volume": 100, "amount": 1000,
                 "turnover": 0.5, "adj_factor": None}]
        return rows, ["2026-12-03"]     # 12-03 停牌

    monkeypatch.setattr(SR, "sina_daily", fake_sina)
    monkeypatch.setattr(SR, "baostock_daily", fake_bs)
    days = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]
    rows, susp, errs = I.fetch_code("600000.SH", "2026-12-01", "2026-12-04", days)
    assert [r["trade_date"] for r in rows] == ["2026-12-02"]
    assert susp == ["2026-12-03"]
    assert errs == []


def test_fetch_code_falls_back_when_primary_fails(monkeypatch):
    def bad_sina(code, s, e):
        raise RuntimeError("sina down")

    def ok_bs(code, s, e):
        return [{"code": code, "trade_date": "2026-12-02", "open": 10, "high": 10,
                 "low": 10, "close": 10, "volume": 100, "amount": 1000,
                 "turnover": 0.5, "adj_factor": None}], []

    monkeypatch.setattr(SR, "sina_daily", bad_sina)
    monkeypatch.setattr(SR, "baostock_daily", ok_bs)
    rows, susp, errs = I.fetch_code("600000.SH", "2026-12-02", "2026-12-02",
                                    ["2026-12-02"])
    assert len(rows) == 1 and errs


# ---------------------------------------------------------------- write / recompute

def test_write_rows_does_not_overwrite(db):
    db.execute("UPDATE stock_daily SET close=99 WHERE trade_date='2026-12-01'")
    db.commit()
    # 直接调用底层写入会 REPLACE，但主循环会先过滤 exist；这里验证过滤函数
    exist = I._rows_existing(db, "600000.SH", "2026-12-01", "2026-12-04")
    assert exist == {"2026-12-01", "2026-12-04"}


def test_recompute_derived(db):
    # 补一条 12-02，并修正 12-04 收盘，触发重算
    db.execute(
        "INSERT INTO stock_daily(code,trade_date,open,high,low,close,volume,amount,as_of)"
        " VALUES('600000.SH','2026-12-02',10,10.5,9.9,10.5,100,1000,'2026-12-02 15:30:00')")
    db.commit()
    I.recompute_derived(db, ["600000.SH"])
    rows = {r["trade_date"]: dict(r) for r in db.execute(
        "SELECT trade_date,pre_close,pct_chg FROM stock_daily WHERE code='600000.SH'")}
    assert rows["2026-12-01"]["pre_close"] is None          # 首行不补 0
    assert rows["2026-12-02"]["pre_close"] == 10
    assert rows["2026-12-02"]["pct_chg"] == 5.0
    assert rows["2026-12-04"]["pre_close"] == 10.5


def test_recompute_respects_limit_pool(db):
    db.execute(
        "INSERT INTO limit_up_pool(code,trade_date,limit_type,as_of)"
        " VALUES('600000.SH','2026-12-04','up','2026-12-04 15:30:00')")
    db.commit()
    I.recompute_derived(db, ["600000.SH"])
    v = db.execute("SELECT is_limit_up FROM stock_daily"
                   " WHERE code='600000.SH' AND trade_date='2026-12-04'").fetchone()[0]
    assert v == 1                                            # 池标 up 优先于价格派生
