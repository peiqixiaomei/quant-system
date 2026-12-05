"""adj_factor / 交易日历 / as_of。"""
from __future__ import annotations

from data.quality.checks import adj_factor, as_of, calendar
from data.quality.checks.base import Context

from .conftest import insert_rows, stock_row


# ------------------------------------------------------------------ adj_factor
def test_adj_compliant(con):
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2026-12-01", adj_factor=0.9),
        stock_row(code="000001.SZ", trade_date="2026-12-02", adj_factor=0.95),
        stock_row(code="000001.SZ", trade_date="2026-12-03", adj_factor=1.0),
    ])
    res = adj_factor.run(con, Context())
    assert res.findings == []


def test_adj_decreasing_flagged(con):
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2026-12-01", adj_factor=1.0),
        stock_row(code="000001.SZ", trade_date="2026-12-02", adj_factor=0.9),
    ])
    res = adj_factor.run(con, Context())
    f = next(f for f in res.findings if f.kind == "adj_decreasing")
    assert f.severity == "ERROR"


def test_adj_missing_flagged(con):
    insert_rows(con, [stock_row(adj_factor=None)])
    res = adj_factor.run(con, Context())
    f = next(f for f in res.findings if f.kind == "adj_missing")
    assert f.severity == "WARN"
    assert f.samples


def test_adj_jump_flagged(con):
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2026-12-01", adj_factor=0.3),
        stock_row(code="000001.SZ", trade_date="2026-12-02", adj_factor=1.0),
    ])
    res = adj_factor.run(con, Context())
    f = next(f for f in res.findings if f.kind == "adj_jump")
    assert f.severity == "WARN"


# ------------------------------------------------------------------ 交易日历
def _seed_calendar_tables(con, dates):
    for d in dates:
        con.execute(
            "INSERT INTO limit_up_pool(code,trade_date,limit_type,as_of) "
            "VALUES('000001.SZ',?,?,?)", (d, "up", "2026-12-04 16:00:00"))
    con.commit()


def test_calendar_compliant(con):
    dates = ["2026-12-01", "2026-12-02", "2026-12-03"]
    insert_rows(con, [stock_row(code="000001.SZ", trade_date=d) for d in dates])
    _seed_calendar_tables(con, dates)
    res = calendar.run(con, Context())
    assert res.findings == []


def test_calendar_missing_day_downgraded_info(con):
    dates = ["2026-12-01", "2026-12-02", "2026-12-03"]
    insert_rows(con, [stock_row(code="000001.SZ", trade_date=d)
                      for d in dates[:2]])
    _seed_calendar_tables(con, dates)
    res = calendar.run(con, Context(partial=True))
    f = next(f for f in res.findings if f.kind == "missing_trading_day")
    assert f.severity == "INFO"
    assert f.impact["days"] == 1


def test_calendar_missing_day_warn_when_not_partial(con):
    dates = ["2026-12-01", "2026-12-02"]
    insert_rows(con, [stock_row(code="000001.SZ", trade_date=dates[0])])
    _seed_calendar_tables(con, dates)
    res = calendar.run(con, Context(partial=False))
    f = next(f for f in res.findings if f.kind == "missing_trading_day")
    assert f.severity == "WARN"


def test_calendar_weekend_data_error(con):
    # 2026-12-05 是周六
    insert_rows(con, [stock_row(code="000001.SZ", trade_date="2026-12-05")])
    _seed_calendar_tables(con, ["2026-12-04", "2026-12-05"])
    res = calendar.run(con, Context())
    f = next(f for f in res.findings if f.kind == "weekend_data")
    assert f.severity == "ERROR"


def test_calendar_skipped_without_reference(con):
    insert_rows(con, [stock_row()])
    res = calendar.run(con, Context())
    assert res.skipped is not None


# ------------------------------------------------------------------ as_of
def test_asof_compliant(con):
    insert_rows(con, [stock_row(as_of="2026-12-04 15:30:00")])
    res = as_of.run(con, Context())
    assert res.findings == []


def test_asof_missing_flagged(con):
    insert_rows(con, [stock_row(as_of="")])
    res = as_of.run(con, Context())
    f = next(f for f in res.findings if f.kind == "as_of_missing")
    assert f.severity == "ERROR"
    assert f.impact["rows"] == 1


def test_asof_before_trade_date_flagged(con):
    insert_rows(con, [stock_row(trade_date="2026-12-04", as_of="2026-12-03 15:30:00")])
    res = as_of.run(con, Context())
    f = next(f for f in res.findings if f.kind == "as_of_before_trade_date")
    assert f.severity == "ERROR"


def test_asof_before_close_warn(con):
    insert_rows(con, [stock_row(trade_date="2026-12-04", as_of="2026-12-04 14:00:00")])
    res = as_of.run(con, Context())
    f = next(f for f in res.findings if f.kind == "as_of_before_close")
    assert f.severity == "WARN"
