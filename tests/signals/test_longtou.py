"""龙头首阴：正常命中 / 边界 / 样本不足 / ST 剔除 / 无数据日 / 跌停首阴 / 防未来。"""
from __future__ import annotations

import sqlite3

from signals.base import AsOfViolation, guard_as_of, Bar
from signals.longtou_shouyin import LongtouShouyin
from signals.view import open_view


def _add_st_table(path, st_codes):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE stock_meta (code TEXT PRIMARY KEY, is_st INTEGER)")
    conn.executemany(
        "INSERT INTO stock_meta VALUES (?,1)", [(c,) for c in st_codes]
    )
    conn.commit()
    conn.close()


def _board_then_yin(b, code, dates, board=3, yin_pct=-4.0, yin_limit_down=0):
    """在 dates 末尾构造：前 board 天连续涨停，最后一天收阴。"""
    seq = dates[-(board + 1):]
    price = 10.0
    for i, d in enumerate(seq[:-1]):
        b.limit_up(code, d, board=i + 1)
        b.bar(code, d, price, price * 1.1, pre_close=price, pct_chg=10.0)
        price *= 1.1
    last = seq[-1]
    pre = price
    close = pre * (1 + yin_pct / 100)
    b.bar(code, last, pre, close, high=pre, low=close,
          pre_close=pre, is_limit_down=yin_limit_down)
    return last


def test_normal_hit(make_db, dates):
    def build(b):
        _board_then_yin(b, "600001.SH", dates)
        # 别的票提供日历尾部但无涨停
        b.flat_days("600002.SH", dates[-1:])

    path = make_db(build)
    view = open_view(path, dates[-1])
    run = LongtouShouyin().run(view, dates[-1])
    assert run.status == "ok"
    assert len(run.results) == 1
    r = run.results[0]
    assert r.code == "600001.SH"
    assert r.direction == 1
    assert r.trade_date == dates[-1]
    assert "断板前3连板" in r.reason
    assert run.disclaimer == "研究参考 · 不可执行 · 未回测"
    assert run.status == "ok"


def test_boundary_min_streak_equal(make_db, dates):
    """连板数恰好等于 min_streak=3 命中；调到 4 则不再命中。"""
    def build(b):
        _board_then_yin(b, "600001.SH", dates, board=3)
        b.flat_days("600002.SH", dates[-1:])

    path = make_db(build)
    view = open_view(path, dates[-1])
    hit3 = LongtouShouyin().run(view, dates[-1], {"min_streak": 3})
    hit4 = LongtouShouyin().run(view, dates[-1], {"min_streak": 4})
    assert len(hit3.results) == 1
    assert len(hit4.results) == 0


def test_sample_insufficient(make_db, dates):
    """连板高度 2 < min_streak 3，不命中。"""
    def build(b):
        _board_then_yin(b, "600001.SH", dates, board=2)
        b.flat_days("600002.SH", dates[-1:])

    path = make_db(build)
    view = open_view(path, dates[-1])
    run = LongtouShouyin().run(view, dates[-1])
    assert run.results == []


def test_st_excluded(make_db, dates):
    def build(b):
        _board_then_yin(b, "600001.SH", dates)
        b.flat_days("600002.SH", dates[-1:])

    path = make_db(build)
    _add_st_table(path, ["600001"])
    view = open_view(path, dates[-1])
    run = LongtouShouyin().run(view, dates[-1], {"exclude_st": True})
    assert run.results == []
    assert run.meta["skipped"]["st"] == 1
    # 关闭剔除则命中
    run2 = LongtouShouyin().run(view, dates[-1], {"exclude_st": False})
    assert len(run2.results) == 1


def test_no_data_day(make_db, dates):
    def build(b):
        _board_then_yin(b, "600001.SH", dates)

    path = make_db(build)
    # 该日无任何日线
    view = open_view(path, "2030-01-01")
    run = LongtouShouyin().run(view, "2030-01-01")
    assert run.status == "no_data"
    assert run.results == []


def test_limit_down_first_yin_not_skipped(make_db, dates):
    """第一根阴线是跌停：默认不命中，且不会跳到后面的阴线；开启开关才命中。"""
    def build(b):
        seq = dates[-5:]
        price = 10.0
        for i, d in enumerate(seq[:3]):
            b.limit_up("600001.SH", d, board=i + 1)
            b.bar("600001.SH", d, price, price * 1.1, pre_close=price, pct_chg=10.0)
            price *= 1.1
        # 断板后第 1 天：跌停阴线
        b.bar("600001.SH", seq[3], price, price * 0.9, high=price,
              low=price * 0.9, pre_close=price, is_limit_down=1)
        # 断板后第 2 天：普通阴线（若错误跳过跌停会命中这根）
        p2 = price * 0.9
        b.bar("600001.SH", seq[4], p2, p2 * 0.97, high=p2,
              low=p2 * 0.97, pre_close=p2)
        b.flat_days("600002.SH", dates[-1:])

    path = make_db(build)
    view = open_view(path, dates[-1])
    run = LongtouShouyin().run(view, dates[-1], {"include_limit_down": False})
    assert run.results == []
    assert run.meta["skipped"]["limit_down_first_yin"] == 1

    run2 = LongtouShouyin().run(view, dates[-1], {"include_limit_down": True})
    assert len(run2.results) == 1
    assert run2.results[0].trade_date == dates[-2]


def test_future_data_rejected(make_db, dates):
    """库里存在 trade_date 之后的阴线，不得被用于首阴判定。"""
    def build(b):
        seq = dates[-4:]
        price = 10.0
        for i, d in enumerate(seq[:3]):
            b.limit_up("600001.SH", d, board=i + 1)
            b.bar("600001.SH", d, price, price * 1.1, pre_close=price, pct_chg=10.0)
            price *= 1.1
        # 未来日（> trade_date）才有阴线
        future = "2030-01-02"
        b.bar("600001.SH", future, price, price * 0.9, high=price,
              low=price * 0.9, pre_close=price)
        b.flat_days("600002.SH", dates[-1:])

    path = make_db(build)
    trade_date = dates[-1]
    view = open_view(path, trade_date)
    # 视图本身不返回未来行
    assert all(b.trade_date <= trade_date for b in view.bars("600001.SH"))
    # guard_as_of 直接拒绝未来行
    try:
        guard_as_of([Bar("600001.SH", "2030-01-02", 1, 1, 1, 1, 1, 1)], trade_date)
        raise AssertionError("应抛 AsOfViolation")
    except AsOfViolation:
        pass
    # 信号只看到 trade_date 及之前，断板后无阴线 -> 不命中
    run = LongtouShouyin().run(view, trade_date)
    assert run.results == []


def test_scope_market_requires_max_board(make_db, dates):
    """scope=market：断板前连板数低于全市场当日最高则不命中。"""
    def build(b):
        _board_then_yin(b, "600001.SH", dates, board=3)
        # 另一只票当日最高 5 连板（无首阴，仅抬高市场最高）
        for i, d in enumerate(dates[-5:]):
            b.limit_up("600003.SH", d, board=i + 1)
            b.bar("600003.SH", d, 10, 11, pre_close=10, pct_chg=10.0)
        b.flat_days("600002.SH", dates[-1:])

    path = make_db(build)
    view = open_view(path, dates[-1])
    run = LongtouShouyin().run(view, dates[-1], {"scope": "market"})
    assert run.results == []
    assert run.meta["skipped"]["not_leader"] >= 1


def test_st_uses_history_not_snapshot(make_db, dates):
    """历史逐日 ST 优先：快照标 ST，但首阴当日历史未 ST -> 不剔除（消除前视偏差）。"""
    def build(b):
        _board_then_yin(b, "600001.SH", dates)
        b.flat_days("600002.SH", dates[-1:])

    path = make_db(build)
    # 快照说它是 ST（今天的状态），但历史该日 is_st=0
    _add_st_table(path, ["600001"])
    conn = sqlite3.connect(path)
    conn.execute("UPDATE stock_daily SET is_st=0")
    conn.commit()
    conn.close()
    view = open_view(path, dates[-1])
    run = LongtouShouyin().run(view, dates[-1], {"exclude_st": True})
    assert len(run.results) == 1
    assert run.meta["st_source"] == "stock_daily.is_st"
    assert run.meta["st_snapshot_source"] == "stock_meta"
    assert run.meta["skipped"]["st"] == 0


def test_st_history_excludes_when_st_on_date(make_db, dates):
    """首阴当日历史 is_st=1 -> 剔除。"""
    def build(b):
        _board_then_yin(b, "600001.SH", dates)
        b.flat_days("600002.SH", dates[-1:])

    path = make_db(build)
    conn = sqlite3.connect(path)
    conn.execute("UPDATE stock_daily SET is_st=0")
    conn.execute("UPDATE stock_daily SET is_st=1 WHERE code='600001.SH' AND trade_date=?",
                 (dates[-1],))
    conn.commit()
    conn.close()
    run = LongtouShouyin().run(open_view(path, dates[-1]), dates[-1], {"exclude_st": True})
    assert run.results == []
    assert run.meta["skipped"]["st"] == 1
