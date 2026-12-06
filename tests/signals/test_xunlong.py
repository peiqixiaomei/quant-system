"""寻龙主图：卧龙起势命中 / 可复现 / 无未来 / 样本不足 / 参数校验 / 无数据日。"""
from __future__ import annotations

from signals.view import open_view
from signals.xunlong import Xunlong

CODE = "600001.SH"


def _rising_base(b, dates, n=40, price=10.0, step=0.02):
    """缓慢上行、MA5/10/30 多头排列的底仓，返回最后一天价格。"""
    p = price
    for d in dates[:n]:
        p += step
        b.bar(CODE, d, p, p, high=p + 0.01, low=p - 0.01,
              volume=1000, pre_close=p - step)
    return p


def _wolong_day(b, date, prev):
    """开盘在三条均线下方、收盘站上三条均线。"""
    b.bar(CODE, date, prev - 0.6, prev + 0.6, high=prev + 0.65, low=prev - 0.65,
          volume=3000, pre_close=prev)


def test_wolong_hit(make_db, dates):
    def build(b):
        prev = _rising_base(b, dates, n=40)
        _wolong_day(b, dates[40], prev)
        b.flat_days("600002.SH", dates[:41])

    path = make_db(build)
    run = Xunlong().run(open_view(path, dates[40]), dates[40])
    assert run.status == "ok"
    assert len(run.results) == 1
    r = run.results[0]
    assert r.code == CODE
    assert r.direction == 1
    assert "wolong" in r.reason
    assert "寻龙线" in r.reason
    assert run.disclaimer == "研究参考 · 不可执行 · 未回测"


def test_reproducible(make_db, dates):
    def build(b):
        prev = _rising_base(b, dates, n=40)
        _wolong_day(b, dates[40], prev)

    path = make_db(build)
    a = Xunlong().run(open_view(path, dates[40]), dates[40])
    b = Xunlong().run(open_view(path, dates[40]), dates[40])
    assert [x.to_dict() for x in a.results] == [x.to_dict() for x in b.results]


def test_future_data_not_used(make_db, dates):
    """trade_date 之后补一根巨量大阳，不改变当日判定。"""
    def build(b):
        prev = _rising_base(b, dates, n=40)
        _wolong_day(b, dates[40], prev)
        b.bar(CODE, "2030-01-02", 11, 20, high=20, low=11, volume=99999, pre_close=11)

    path = make_db(build)
    view = open_view(path, dates[40])
    assert all(x.trade_date <= dates[40] for x in view.bars(CODE))
    assert len(Xunlong().run(view, dates[40]).results) == 1


def test_sample_insufficient(make_db, dates):
    """只有 30 根，低于 min_bars=35。"""
    def build(b):
        _rising_base(b, dates, n=30)

    path = make_db(build)
    run = Xunlong().run(open_view(path, dates[29]), dates[29])
    assert run.results == []
    assert run.meta["skipped"]["insufficient_history"] >= 1


def test_param_choices_validated(make_db, dates):
    """pattern 只接受已定义枚举，非法值抛 ParamError。"""
    from signals.base import ParamError

    def build(b):
        _rising_base(b, dates, n=40)

    path = make_db(build)
    try:
        Xunlong().run(open_view(path, dates[40]), dates[40], {"pattern": "bogus"})
        raise AssertionError("应抛 ParamError")
    except ParamError:
        pass


def test_require_single_yang_filters(make_db, dates):
    """开启单阳要求后，涨幅不到 min_gain 的卧龙日被过滤。"""
    def build(b):
        prev = _rising_base(b, dates, n=40)
        _wolong_day(b, dates[40], prev)

    path = make_db(build)
    off = Xunlong().run(open_view(path, dates[40]), dates[40])
    on = Xunlong().run(
        open_view(path, dates[40]), dates[40],
        {"require_single_yang": True, "min_gain": 15.0},
    )
    assert len(off.results) == 1
    assert on.results == []
    assert on.meta["skipped"]["not_single_yang"] >= 1


def test_no_data_day(make_db, dates):
    def build(b):
        _rising_base(b, dates, n=40)

    path = make_db(build)
    run = Xunlong().run(open_view(path, "2030-01-01"), "2030-01-01")
    assert run.status == "no_data"
    assert run.results == []
