"""底部六阶：D6 命中 / 可复现 / 无未来 / 样本不足 / ST / min_stage / 无数据日。"""
from __future__ import annotations

import sqlite3

from signals.bottom_six import BottomSix
from signals.view import open_view

CODE = "600001.SH"


def _decline_leg(b, dates, n_base=120):
    """前 60 日高位 20，随后 60 日跌到 10；返回第 120 根的下标。"""
    for d in dates[:60]:
        b.bar(CODE, d, 20.0, 20.0, high=20.5, low=19.8, volume=1000, pre_close=20.0)
    price = 20.0
    for d in dates[60:120]:
        price -= (20.0 - 10.0) / 60.0
        b.bar(CODE, d, price, price, high=price + 0.2, low=price - 0.2,
              volume=1000, pre_close=price)
    return n_base


def _full_structure(b, dates, extra_tail=2):
    """D2 涨停 -> 4 日平台 -> D4 涨停 -> 2 日 -> D5 放量突破 -> 2 日站稳。"""
    _decline_leg(b, dates)
    d2 = 120
    b.bar(CODE, dates[d2], 10.1, 11.0, high=11.0, low=10.0, volume=2500, pre_close=10.0)
    for i in range(d2 + 1, d2 + 5):  # 121..124 平台
        b.bar(CODE, dates[i], 10.8, 10.8, high=10.9, low=10.6, volume=1000, pre_close=10.8)
    d4 = d2 + 5  # 125
    b.bar(CODE, dates[d4], 10.9, 11.88, high=11.88, low=11.0, volume=1600, pre_close=10.8)
    for i in range(d4 + 1, d4 + 4):  # 126..128 平台延续
        b.bar(CODE, dates[i], 11.9, 11.9, high=11.95, low=11.85, volume=1000, pre_close=11.9)
    d5 = d4 + 4  # 129
    b.bar(CODE, dates[d5], 11.95, 12.4, high=12.45, low=11.9, volume=2000, pre_close=11.9)
    b.bar(CODE, dates[d5 + 1], 12.5, 12.5, high=12.55, low=12.4, volume=1200, pre_close=12.4)
    b.bar(CODE, dates[d5 + 2], 12.6, 12.6, high=12.65, low=12.5, volume=1200, pre_close=12.5)
    return dates[d5 + 2]


def _add_st_table(path, st_codes):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE stock_meta (code TEXT PRIMARY KEY, is_st INTEGER)")
    conn.executemany("INSERT INTO stock_meta VALUES (?,1)", [(c,) for c in st_codes])
    conn.commit()
    conn.close()


def test_d6_hit(make_db, dates):
    def build(b):
        _full_structure(b, dates)

    path = make_db(build)
    run = BottomSix().run(open_view(path, dates[131]), dates[131])
    assert run.status == "ok"
    assert len(run.results) == 1
    r = run.results[0]
    assert r.code == CODE
    assert r.direction == 1
    assert "D6" in r.reason
    assert 0.0 <= r.score <= 1.0
    assert run.disclaimer == "研究参考 · 不可执行 · 未回测"


def test_reproducible(make_db, dates):
    def build(b):
        _full_structure(b, dates)

    path = make_db(build)
    a = BottomSix().run(open_view(path, dates[131]), dates[131])
    b = BottomSix().run(open_view(path, dates[131]), dates[131])
    assert [x.to_dict() for x in a.results] == [x.to_dict() for x in b.results]


def test_future_data_not_used(make_db, dates):
    """trade_date 之后补一根暴跌，不影响当日判定。"""
    def build(b):
        _full_structure(b, dates)
        b.bar(CODE, "2030-01-02", 12.6, 6.0, high=12.6, low=6.0, volume=99999, pre_close=12.6)

    path = make_db(build)
    view = open_view(path, dates[131])
    assert all(x.trade_date <= dates[131] for x in view.bars(CODE))
    run = BottomSix().run(view, dates[131])
    assert len(run.results) == 1


def test_sample_insufficient(make_db, dates):
    def build(b):
        # 只有 80 根日线，低于 sample_gate=120，不参与判定。
        b.flat_days(CODE, dates[:80])

    path = make_db(build)
    run = BottomSix().run(open_view(path, dates[79]), dates[79])
    assert run.results == []
    assert run.meta["skipped"]["insufficient_history"] >= 1


def test_st_excluded(make_db, dates):
    def build(b):
        _full_structure(b, dates)

    path = make_db(build)
    _add_st_table(path, ["600001"])
    run = BottomSix().run(open_view(path, dates[131]), dates[131])
    assert run.results == []
    assert run.meta["skipped"]["st"] == 1
    run2 = BottomSix().run(open_view(path, dates[131]), dates[131], {"exclude_st": False})
    assert len(run2.results) == 1


def test_min_stage_filter(make_db, dates):
    """结构只到 D4 时，min_stage=D6 应过滤掉。"""
    def build(b):
        _decline_leg(b, dates)
        b.bar(CODE, dates[120], 10.1, 11.0, high=11.0, low=10.0, volume=2500, pre_close=10.0)
        for i in range(121, 125):
            b.bar(CODE, dates[i], 10.8, 10.8, high=10.9, low=10.6, volume=1000, pre_close=10.8)
        b.bar(CODE, dates[125], 10.9, 11.88, high=11.88, low=11.0,
              volume=1600, pre_close=10.8)
        for i in range(126, 130):
            b.bar(CODE, dates[i], 11.9, 11.9, high=11.95, low=11.85,
                  volume=1000, pre_close=11.9)

    path = make_db(build)
    base = BottomSix().run(open_view(path, dates[129]), dates[129], {"min_stage": "D2"})
    assert len(base.results) == 1
    assert "D4" in base.results[0].reason
    high = BottomSix().run(open_view(path, dates[129]), dates[129], {"min_stage": "D6"})
    assert high.results == []
    assert high.meta["skipped"]["below_min_stage"] == 1


def test_no_data_day(make_db, dates):
    def build(b):
        _full_structure(b, dates)

    path = make_db(build)
    run = BottomSix().run(open_view(path, "2030-01-01"), "2030-01-01")
    assert run.status == "no_data"
    assert run.results == []
