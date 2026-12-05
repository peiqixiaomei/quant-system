"""一阳穿四线：正常命中 / 边界 / 样本不足 / ST 剔除 / 无数据日 / 防未来 / 进阶。"""
from __future__ import annotations

import sqlite3

from signals.view import open_view
from signals.yiyang_chuansixian import YiyangChuansixian


def _add_st_table(path, st_codes):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE stock_meta (code TEXT PRIMARY KEY, is_st INTEGER)")
    conn.executemany("INSERT INTO stock_meta VALUES (?,1)", [(c,) for c in st_codes])
    conn.commit()
    conn.close()


def _base_series(b, code, dates, price=10.0, volume=1000, turnover=None, n=None):
    """构造 n-1 天横盘（最后一天留给 ``_breakout`` 写入，避免主键冲突）。"""
    ds = dates if n is None else dates[-n:]
    b.flat_days(code, ds[:-1], price=price, volume=volume, turnover=turnover)
    return ds


def _breakout(b, code, date, prev_close=10.0, open_=9.6, close=10.8, volume=3000,
              turnover=None, high=None):
    """一阳穿四线：open < 四均线 < close，量比 3，实体 12.5%。"""
    b.bar(code, date, open_, close,
          high=high if high is not None else close,
          low=open_, volume=volume, pre_close=prev_close, turnover=turnover)


def test_normal_hit(make_db, dates):
    def build(b):
        ds = _base_series(b, "600001.SH", dates, n=130)
        _breakout(b, "600001.SH", ds[-1])

    path = make_db(build)
    view = open_view(path, dates[-1])
    run = YiyangChuansixian().run(view, dates[-1], {"min_float_mv": 0})
    assert run.status == "ok"
    assert len(run.results) == 1
    r = run.results[0]
    assert r.code == "600001.SH"
    assert r.direction == 1
    assert "穿四线" in r.reason
    assert run.disclaimer == "研究参考 · 不可执行 · 未回测"


def test_boundary_volume_ratio_exact(make_db, dates):
    """量比恰好 1.5 应命中；1.49 不命中。"""
    def build(vol):
        def _b(b):
            ds = _base_series(b, "600001.SH", dates, n=130, volume=1000)
            _breakout(b, "600001.SH", ds[-1], volume=vol)
        return _b

    p1 = make_db(build(1500))
    run1 = YiyangChuansixian().run(open_view(p1, dates[-1]), dates[-1],
                                   {"min_float_mv": 0})
    assert len(run1.results) == 1

    p2 = make_db(build(1490))
    run2 = YiyangChuansixian().run(open_view(p2, dates[-1]), dates[-1],
                                   {"min_float_mv": 0})
    assert run2.results == []


def test_boundary_body_exact_5pct(make_db, dates):
    """实体恰好 5% 命中（>= 5%），4.9% 不命中。"""
    def build(close):
        def _b(b):
            ds = _base_series(b, "600001.SH", dates, n=130)
            _breakout(b, "600001.SH", ds[-1], open_=10.0, close=close, volume=3000)
        return _b

    p1 = make_db(build(10.5))
    assert len(YiyangChuansixian().run(open_view(p1, dates[-1]), dates[-1],
                                       {"min_float_mv": 0}).results) == 1

    p2 = make_db(build(10.49))
    assert YiyangChuansixian().run(open_view(p2, dates[-1]), dates[-1],
                                   {"min_float_mv": 0}).results == []


def test_sample_insufficient(make_db, dates):
    """日线不足 60 根，MA60 无法计算，不命中。"""
    def build(b):
        ds = _base_series(b, "600001.SH", dates, n=40)
        _breakout(b, "600001.SH", ds[-1])

    path = make_db(build)
    run = YiyangChuansixian().run(open_view(path, dates[-1]), dates[-1],
                                  {"min_float_mv": 0, "min_listed_days": 0})
    assert run.results == []
    assert run.meta["skipped"]["insufficient_history"] >= 1


def test_listed_too_short(make_db, dates):
    """日线 80 根但 min_listed_days=120，被剔除。"""
    def build(b):
        ds = _base_series(b, "600001.SH", dates, n=80)
        _breakout(b, "600001.SH", ds[-1])

    path = make_db(build)
    run = YiyangChuansixian().run(open_view(path, dates[-1]), dates[-1],
                                  {"min_float_mv": 0})
    assert run.results == []
    assert run.meta["skipped"]["listed_too_short"] == 1


def test_st_excluded(make_db, dates):
    def build(b):
        ds = _base_series(b, "600001.SH", dates, n=130)
        _breakout(b, "600001.SH", ds[-1])

    path = make_db(build)
    _add_st_table(path, ["600001"])
    view = open_view(path, dates[-1])
    run = YiyangChuansixian().run(view, dates[-1], {"min_float_mv": 0})
    assert run.results == []
    assert run.meta["skipped"]["st"] == 1
    run2 = YiyangChuansixian().run(view, dates[-1],
                                   {"min_float_mv": 0, "exclude_st": False})
    assert len(run2.results) == 1


def test_no_data_day(make_db, dates):
    def build(b):
        _base_series(b, "600001.SH", dates, n=80)

    path = make_db(build)
    run = YiyangChuansixian().run(open_view(path, "2030-01-01"), "2030-01-01",
                                  {"min_float_mv": 0})
    assert run.status == "no_data"
    assert run.results == []


def test_turnover_filter(make_db, dates):
    """换手率 35% > 30% 被剔除。"""
    def build(turnover):
        def _b(b):
            ds = _base_series(b, "600001.SH", dates, n=130, turnover=1.0)
            _breakout(b, "600001.SH", ds[-1], turnover=turnover)
        return _b

    p1 = make_db(build(35.0))
    run = YiyangChuansixian().run(open_view(p1, dates[-1]), dates[-1],
                                  {"min_float_mv": 0})
    assert run.results == []
    assert run.meta["skipped"]["turnover_too_high"] == 1


def test_float_mv_filter(make_db, dates):
    """流通市值反算 < 20 亿被剔除（turnover 高 -> 市值小）。"""
    def build(b):
        ds = _base_series(b, "600001.SH", dates, n=130, turnover=20.0)
        _breakout(b, "600001.SH", ds[-1], volume=3000, turnover=20.0)

    path = make_db(build)
    # 3000 股 * close 10.8 * 100 / 20% = 162,000 元，远小于 20 亿
    run = YiyangChuansixian().run(open_view(path, dates[-1]), dates[-1])
    assert run.results == []
    assert run.meta["skipped"]["float_mv_too_small"] == 1


def test_future_data_not_used(make_db, dates):
    """未来日出现更大成交量，不得改变当日量比判定。"""
    def build(b):
        ds = _base_series(b, "600001.SH", dates, n=130)
        _breakout(b, "600001.SH", ds[-1], volume=1400)  # 量比 1.4 < 1.5
        b.bar("600001.SH", "2030-01-02", 10, 11, volume=99999, pre_close=10)

    path = make_db(build)
    view = open_view(path, dates[-1])
    run = YiyangChuansixian().run(view, dates[-1], {"min_float_mv": 0})
    assert run.results == []  # 未来巨量不影响
    assert all(b.trade_date <= dates[-1] for b in view.bars("600001.SH"))


def test_advanced_all_three(make_db, dates):
    """进阶三条：前一日 MA20>MA60、前 10 日振幅 ≤20%、high 破前 30 日最高。"""
    def build(b):
        # 前 80 天缓慢上行，保证 MA20>MA60 且 10 日振幅小
        ds = dates[-131:]
        price = 8.0
        for i, d in enumerate(ds[:-1]):
            price += 0.02
            b.bar("600001.SH", d, price, price, price + 0.02, price - 0.02,
                  volume=1000, pre_close=price - 0.02, pct_chg=0.25)
        last = ds[-1]
        prev = price
        # 突破：open 低于 MA60，high 破前 30 日最高，实体 >5%，量比 >1.5
        b.bar("600001.SH", last, prev - 1.2, prev * 1.06,
              high=prev * 1.08, low=prev - 1.2, volume=3000,
              pre_close=prev, turnover=1.0)

    path = make_db(build)
    view = open_view(path, dates[-1])
    base = YiyangChuansixian().run(view, dates[-1], {"min_float_mv": 0})
    adv = YiyangChuansixian().run(view, dates[-1],
                                  {"min_float_mv": 0, "advanced": True})
    assert len(base.results) == 1
    assert len(adv.results) == 1
    assert "进阶:" in adv.results[0].reason


def test_st_history_overrides_snapshot(make_db, dates):
    """快照 ST 但当日历史 is_st=0：不剔除；st_source 标历史。"""
    def build(b):
        ds = _base_series(b, "600001.SH", dates, n=130)
        _breakout(b, "600001.SH", ds[-1])

    path = make_db(build)
    _add_st_table(path, ["600001"])
    conn = sqlite3.connect(path)
    conn.execute("UPDATE stock_daily SET is_st=0")
    conn.commit()
    conn.close()
    run = YiyangChuansixian().run(open_view(path, dates[-1]), dates[-1], {"min_float_mv": 0})
    assert len(run.results) == 1
    assert run.meta["st_source"] == "stock_daily.is_st"


def test_st_falls_back_to_snapshot_when_no_history(make_db, dates):
    """is_st 全 NULL（未重采）：降级 stock_meta 快照，行为与旧版一致。"""
    def build(b):
        ds = _base_series(b, "600001.SH", dates, n=130)
        _breakout(b, "600001.SH", ds[-1])

    path = make_db(build)
    _add_st_table(path, ["600001"])
    run = YiyangChuansixian().run(open_view(path, dates[-1]), dates[-1], {"min_float_mv": 0})
    assert run.results == []
    assert run.meta["st_source"] == "stock_meta"
    assert run.meta["skipped"]["st"] == 1
