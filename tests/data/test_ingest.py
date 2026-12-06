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


def test_recompute_reads_is_st_and_date_per_row(db):
    """同一 code 内 is_st / trade_date 不同，band 必须逐行取，不能每股算一次。

    深市主板 ST：07-03 前 5%，07-06 起 10%。三行分别封在不同限价：
      A) 000001.SZ 07-02 close=10.00 is_st=1（提供 07-03 的 pre_close）
      B) 000001.SZ 07-03 close=10.50 is_st=1 -> 5% 限价 10.50，应涨停
      C) 000001.SZ 07-06 close=11.55 is_st=0 -> 10% 限价 11.55，应涨停
      D) 000002.SZ 07-03 close=10.00 is_st=0（提供 pre_close）
      E) 000002.SZ 07-06 close=11.00 is_st=1 -> 10% 限价 11.00，应涨停
    旧实现「每股一次 band、且不读 is_st」会把 B 按 10%（11.00）判、漏掉 B。
    """
    db.executemany(
        "INSERT INTO stock_daily(code,trade_date,open,high,low,close,volume,amount,is_st,as_of)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        [
            ("000001.SZ", "2026-07-02", 10.00, 10.00, 10.00, 10.00, 100, 1000, 1,
             "2026-07-02 15:30:00"),
            ("000001.SZ", "2026-07-03", 10.50, 10.50, 10.50, 10.50, 100, 1000, 1,
             "2026-07-03 15:30:00"),
            ("000001.SZ", "2026-07-06", 11.55, 11.55, 11.55, 11.55, 100, 1000, 0,
             "2026-07-06 15:30:00"),
            ("000002.SZ", "2026-07-03", 10.00, 10.00, 10.00, 10.00, 100, 1000, 0,
             "2026-07-03 15:30:00"),
            ("000002.SZ", "2026-07-06", 11.00, 11.00, 11.00, 11.00, 100, 1000, 1,
             "2026-07-06 15:30:00"),
        ])
    db.commit()
    I.recompute_derived(db, ["000001.SZ", "000002.SZ"])
    flags = {(r["code"], r["trade_date"]): r["is_limit_up"] for r in db.execute(
        "SELECT code,trade_date,is_limit_up FROM stock_daily"
        " WHERE trade_date IN ('2026-07-03','2026-07-06')")}
    assert flags[("000001.SZ", "2026-07-03")] == 1   # 5% 限价
    assert flags[("000001.SZ", "2026-07-06")] == 1   # 非 ST 10% 限价
    assert flags[("000002.SZ", "2026-07-06")] == 1   # ST 但 07-06 起 10% 限价


def test_recompute_respects_limit_pool(db):
    db.execute(
        "INSERT INTO limit_up_pool(code,trade_date,limit_type,as_of)"
        " VALUES('600000.SH','2026-12-04','up','2026-12-04 15:30:00')")
    db.commit()
    I.recompute_derived(db, ["600000.SH"])
    v = db.execute("SELECT is_limit_up FROM stock_daily"
                   " WHERE code='600000.SH' AND trade_date='2026-12-04'").fetchone()[0]
    assert v == 1                                            # 池标 up 优先于价格派生


# ---------------------------------------------------------------- pre_close 守卫

def _insert(db, code, d, close, pre_close, pct, high=None, low=None, is_st=0):
    db.execute(
        "INSERT INTO stock_daily(code,trade_date,open,high,low,close,pre_close,pct_chg,"
        "volume,amount,is_st,as_of) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (code, d, close, high if high is not None else close,
         low if low is not None else close, close, pre_close, pct, 100, 1000, is_st,
         f"{d} 15:30:00"))


def test_recompute_keeps_exdate_pre_close_and_pct(db):
    """除权行 pre_close != 上一行 close：重算后 pre_close / pct_chg 逐位不变。

    深市主板非 ST，三行：10.00 -> 除权行 close 5.00 / pre_close 8.33333333
    （交易所除权口径）-> 5.10。旧实现会把除权行 pre_close 覆盖成 10.00。
    """
    _insert(db, "000001.SZ", "2022-03-28", 10.0, 10.0, 0.0)
    _insert(db, "000001.SZ", "2022-03-29", 5.0, 8.33333333, -4.7619)
    _insert(db, "000001.SZ", "2022-03-30", 5.1, 5.0, 2.0)
    db.commit()

    I.recompute_derived(db, ["000001.SZ"])
    r = dict(db.execute("SELECT * FROM stock_daily WHERE code='000001.SZ'"
                        " AND trade_date='2022-03-29'").fetchone())
    assert r["pre_close"] == 8.33333333
    assert r["pct_chg"] == -4.7619
    # 首行 pre_close 已有值也不被清成 NULL
    first = dict(db.execute("SELECT * FROM stock_daily WHERE code='000001.SZ'"
                            " AND trade_date='2022-03-28'").fetchone())
    assert first["pre_close"] == 10.0
    assert first["pct_chg"] == 0.0


def test_recompute_fills_only_null_pre_close(db):
    """pre_close 为 NULL 的行按上一行 close 补；已有值的行不动。"""
    _insert(db, "600001.SH", "2026-12-01", 10.0, None, None)
    _insert(db, "600001.SH", "2026-12-02", 10.5, None, None)
    _insert(db, "600001.SH", "2026-12-03", 10.6, 10.50, 0.9524)
    db.commit()

    I.recompute_derived(db, ["600001.SH"])
    rows = {r["trade_date"]: dict(r) for r in db.execute(
        "SELECT trade_date,pre_close,pct_chg FROM stock_daily WHERE code='600001.SH'")}
    assert rows["2026-12-01"]["pre_close"] is None      # 首行无上一行，仍为 NULL
    assert rows["2026-12-02"]["pre_close"] == 10.0
    assert rows["2026-12-02"]["pct_chg"] == 5.0
    assert rows["2026-12-03"]["pre_close"] == 10.50     # 源值保留
    assert rows["2026-12-03"]["pct_chg"] == 0.9524      # 源 pct 保留


def test_recompute_preclose_guard_is_noop_on_snapshot(db):
    """已有非 NULL pre_close 的行，重算后 pre_close / pct_chg 受影响行数应为 0。"""
    _insert(db, "000001.SZ", "2022-03-28", 10.0, 10.0, 0.0)
    _insert(db, "000001.SZ", "2022-03-29", 5.0, 8.33333333, -4.7619)
    _insert(db, "000002.SZ", "2022-03-28", 20.0, 20.0, 0.0)
    _insert(db, "000002.SZ", "2022-03-29", 19.8, 20.0, -1.0)
    db.commit()
    before = {(r["code"], r["trade_date"]): (r["pre_close"], r["pct_chg"])
              for r in db.execute("SELECT code,trade_date,pre_close,pct_chg FROM stock_daily")}

    I.recompute_derived(db, ["000001.SZ", "000002.SZ"])

    after = {(r["code"], r["trade_date"]): (r["pre_close"], r["pct_chg"])
             for r in db.execute("SELECT code,trade_date,pre_close,pct_chg FROM stock_daily")}
    changed = {k for k in before if before[k] != after[k]}
    assert changed == set()
