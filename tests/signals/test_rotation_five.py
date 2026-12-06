"""轮动主线五维：横截面排序 / 可复现 / 无未来 / 无行业数据 / 参数校验。"""
from __future__ import annotations

from signals.base import ParamError
from signals.rotation_five import RotationFive
from signals.view import open_view

SECTORS = {
    "881101": ["600101.SH", "600102.SH"],
    "881102": ["600201.SH", "600202.SH"],
    "881103": ["600301.SH", "600302.SH"],
}


def _add_industry(b, mapping=None):
    mapping = mapping or {
        code: sec for sec, codes in SECTORS.items() for code in codes
    }
    b.conn.execute("CREATE TABLE stock_industry (code TEXT PRIMARY KEY, sector_code TEXT)")
    b.conn.executemany(
        "INSERT INTO stock_industry VALUES (?,?)", list(mapping.items())
    )


def _add_fund_flow(b, rows):
    b.conn.execute(
        "CREATE TABLE fund_flow (code TEXT, trade_date TEXT, main_net_inflow REAL, "
        "PRIMARY KEY (code, trade_date))"
    )
    b.conn.executemany(
        "INSERT INTO fund_flow VALUES (?,?,?)",
        [(c, d, v) for c, d, v in rows],
    )


def _three_sectors(b, dates, n=40):
    """A 组每天 +2%，B 组持平，C 组每天 -1%；成交额恒定。"""
    for sec, codes in SECTORS.items():
        step = 0.02 if sec == "881101" else (-0.01 if sec == "881103" else 0.0)
        for code in codes:
            p = 10.0
            for d in dates[:n]:
                prev = p
                p = round(p * (1 + step), 4)
                b.bar(code, d, prev, p, high=max(prev, p), low=min(prev, p),
                      volume=1000, pre_close=prev)
    _add_industry(b)


def test_ranks_sectors(make_db, dates):
    def build(b):
        _three_sectors(b, dates)

    path = make_db(build)
    run = RotationFive().run(
        open_view(path, dates[39]), dates[39],
        {"min_members": 2, "top_n": 2},
    )
    assert run.status == "ok"
    assert len(run.results) == 2
    assert run.results[0].code == "881101"
    assert run.results[0].direction == 0
    assert run.results[0].score >= run.results[1].score
    assert run.meta["scope"] == "industry"
    assert run.meta["sectors"] == 3
    assert run.disclaimer == "研究参考 · 不可执行 · 未回测"


def test_reproducible(make_db, dates):
    def build(b):
        _three_sectors(b, dates)

    path = make_db(build)
    a = RotationFive().run(open_view(path, dates[39]), dates[39], {"min_members": 2})
    b = RotationFive().run(open_view(path, dates[39]), dates[39], {"min_members": 2})
    assert [x.to_dict() for x in a.results] == [x.to_dict() for x in b.results]
    assert a.meta == b.meta


def test_future_data_not_used(make_db, dates):
    """trade_date 之后补板块暴涨，不改变当日排序。"""
    def build(b):
        _three_sectors(b, dates)
        for code in SECTORS["881103"]:
            b.bar(code, "2030-01-02", 10, 100, high=100, low=10,
                  volume=99999, pre_close=10)

    path = make_db(build)
    view = open_view(path, dates[39])
    assert all(
        bar.trade_date <= dates[39]
        for bars in view.bars_window(dates[0], dates[39]).values()
        for bar in bars
    )
    run = RotationFive().run(view, dates[39], {"min_members": 2, "top_n": 2})
    assert run.results[0].code == "881101"


def test_fund_flow_used(make_db, dates):
    """有 fund_flow 时资金维度参与，meta 标注来源。"""
    def build(b):
        _three_sectors(b, dates)
        _add_fund_flow(
            b,
            [(code, d, 1e6) for codes in SECTORS.values() for code in codes
             for d in dates[35:40]],
        )

    path = make_db(build)
    run = RotationFive().run(open_view(path, dates[39]), dates[39], {"min_members": 2})
    assert run.status == "ok"
    assert run.meta["fund_source"] == "fund_flow.main_net_inflow"
    assert "warning_fund" not in run.meta


def test_no_industry_data(make_db, dates):
    def build(b):
        for code in ["600101.SH", "600102.SH", "600201.SH"]:
            p = 10.0
            for d in dates[:40]:
                prev = p
                p = round(p * 1.01, 4)
                b.bar(code, d, prev, p, high=p, low=prev, volume=1000, pre_close=prev)

    path = make_db(build)
    run = RotationFive().run(open_view(path, dates[39]), dates[39])
    assert run.status == "no_data"
    assert run.results == []
    assert "行业" in run.meta["reason"]


def test_insufficient_days(make_db, dates):
    def build(b):
        _three_sectors(b, dates, n=6)

    path = make_db(build)
    run = RotationFive().run(open_view(path, dates[5]), dates[5], {"min_members": 2})
    assert run.status == "no_data"
    assert run.results == []


def test_param_validated(make_db, dates):
    def build(b):
        _three_sectors(b, dates)

    path = make_db(build)
    try:
        RotationFive().run(open_view(path, dates[39]), dates[39], {"top_n": 999})
        raise AssertionError("应抛 ParamError")
    except ParamError:
        pass
