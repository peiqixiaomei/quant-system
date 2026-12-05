"""池表检查：pool_calendar / limit_crowding / pool_vs_daily_flags。"""
from __future__ import annotations

from data.quality.checks import limit_crowding, pool_calendar, pool_vs_daily_flags
from data.quality.checks.base import Context

from .conftest import insert_rows, stock_row


def _pool_row(code="000001.SZ", trade_date="2026-12-04", limit_type="up",
              board_count=1):
    return {"code": code, "trade_date": trade_date, "limit_type": limit_type,
            "board_count": board_count, "as_of": "2026-12-04 16:00:00"}


def _add_meta(con, codes):
    for c in codes:
        con.execute(
            "INSERT INTO stock_meta(code,name,is_st,board,as_of) VALUES(?,?,?,?,?)",
            (c, c, 0, None, "2026-12-04 16:00:00"))
    con.commit()


# ---------------------------------------------------------------- pool_calendar
def test_pool_calendar_compliant(con):
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2026-12-03"),
        stock_row(code="000001.SZ", trade_date="2026-12-04"),
    ])
    insert_rows(con, [
        _pool_row(code="000001.SZ", trade_date="2026-12-03", limit_type="up",
                  board_count=1),
        _pool_row(code="000002.SZ", trade_date="2026-12-04", limit_type="break",
                  board_count=None),
        _pool_row(code="000003.SZ", trade_date="2026-12-04", limit_type="down",
                  board_count=None),
    ], table="limit_up_pool")
    # 补齐 sector_daily 让可用性达标
    for d in ("2026-12-03", "2026-12-04"):
        con.execute(
            "INSERT INTO sector_daily(sector_code,sector_name,trade_date,pct_chg,"
            "amount,rank,up_count,down_count,as_of) VALUES(?,?,?,?,?,?,?,?,?)",
            ("BK001", "板块", d, 1.0, 1e8, 1, 10, 5, "2026-12-04 16:00:00"))
    con.commit()
    res = pool_calendar.run(con, Context())
    kinds = {f.kind for f in res.findings}
    assert "board_count_semantics" not in kinds
    assert "pool_missing_days" not in kinds
    assert res.metrics["board_count_semantics_violations"] == 0


def test_pool_calendar_missing_days_and_semantics(con):
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2026-12-03"),
        stock_row(code="000001.SZ", trade_date="2026-12-04"),
        stock_row(code="000001.SZ", trade_date="2026-12-07"),
    ])
    # 池表区间 12-03..12-07，但缺 12-04 与 12-07（12-07 是池区间上界）
    insert_rows(con, [
        _pool_row(code="000001.SZ", trade_date="2026-12-03", limit_type="up",
                  board_count=1),
        # board_count 语义违规：非 up 却有 board_count
        _pool_row(code="000002.SZ", trade_date="2026-12-05", limit_type="break",
                  board_count=2),
        _pool_row(code="000003.SZ", trade_date="2026-12-07", limit_type="up",
                  board_count=1),
    ], table="limit_up_pool")
    res = pool_calendar.run(con, Context(partial=True))
    kinds = {f.kind: f for f in res.findings}
    assert kinds["board_count_semantics"].severity == "ERROR"
    assert kinds["board_count_semantics"].impact["rows"] == 1
    gap = kinds["pool_missing_days"]
    assert gap.severity == "INFO"  # 回填未完成降级
    assert gap.impact["days"] == 1  # 12-04 缺（12-07 池里有）
    assert gap.samples[0]["trade_date"] == "2026-12-04"
    assert "源端缺失" in gap.note


def test_pool_calendar_missing_warn_when_not_partial(con):
    insert_rows(con, [stock_row(trade_date="2026-12-03"),
                      stock_row(trade_date="2026-12-04")])
    # 池区间 12-03..12-05，缺 12-04
    insert_rows(con, [
        _pool_row(code="000001.SZ", trade_date="2026-12-03"),
        _pool_row(code="000002.SZ", trade_date="2026-12-05"),
    ], table="limit_up_pool")
    res = pool_calendar.run(con, Context(partial=False))
    gap = next(f for f in res.findings if f.kind == "pool_missing_days")
    assert gap.severity == "WARN"
    assert gap.impact["days"] == 1


def test_pool_calendar_insufficient_tables_info(con):
    insert_rows(con, [stock_row(trade_date="2026-12-04")])
    insert_rows(con, [_pool_row(trade_date="2026-12-04")], table="limit_up_pool")
    con.execute(
        "INSERT INTO sector_daily(sector_code,sector_name,trade_date,pct_chg,"
        "amount,rank,up_count,down_count,as_of) VALUES(?,?,?,?,?,?,?,?,?)",
        ("BK001", "板块", "2026-12-04", 1.0, None, None, None, None,
         "2026-12-04 16:00:00"))
    con.commit()
    res = pool_calendar.run(con, Context())
    f = next(f for f in res.findings if f.kind == "table_insufficient")
    assert f.severity == "INFO"
    assert "sector_daily" in f.impact["tables"]


def test_pool_calendar_code_coverage(con):
    _add_meta(con, ["000001.SZ", "000002.SZ", "600000.SH"])
    insert_rows(con, [_pool_row(code="000001.SZ", trade_date="2026-12-04")],
                table="limit_up_pool")
    res = pool_calendar.run(con, Context())
    cov = res.metrics["code_coverage"]["limit_up_pool"]
    assert cov["covered"] == 1 and cov["pool_total"] == 3
    assert cov["coverage_rate"] == round(1 / 3, 4)


# ---------------------------------------------------------------- limit_crowding
def _up_rows(con, date, n, board2=0):
    rows = [_pool_row(code=f"{i:06d}.SZ", trade_date=date, board_count=1)
            for i in range(n - board2)]
    rows += [_pool_row(code=f"{1000 + i:06d}.SZ", trade_date=date, board_count=2)
             for i in range(board2)]
    insert_rows(con, rows, table="limit_up_pool")


def test_limit_crowding_compliant(con):
    _up_rows(con, "2026-12-04", 50, board2=5)
    res = limit_crowding.run(con, Context())
    assert res.findings == []
    assert res.metrics["crowded_days"] == 0


def test_limit_crowding_hard_threshold(con):
    _up_rows(con, "2026-12-04", 301, board2=10)
    res = limit_crowding.run(con, Context())
    f = next(f for f in res.findings if f.kind == "limit_up_crowded")
    assert f.severity == "WARN"
    assert "真实行情" in f.note
    assert f.impact["days"] == 1
    assert f.samples[0]["up_count"] == 301


def test_limit_crowding_ratio_threshold(con):
    # 200 家 up，其中 120 家 board_count>=2 → 占比 60% > 50%
    _up_rows(con, "2026-12-04", 200, board2=120)
    res = limit_crowding.run(con, Context())
    f = next(f for f in res.findings if f.kind == "limit_up_crowded")
    assert f.samples[0]["board2_ratio"] == 0.6


def test_limit_crowding_ratio_below_min_count_not_flagged(con):
    # 80 家 up，占比 60% 但 n<100 → 不报
    _up_rows(con, "2026-12-04", 80, board2=48)
    res = limit_crowding.run(con, Context())
    assert res.metrics["crowded_days"] == 0


# ---------------------------------------------------------------- pool_vs_daily
def test_pool_vs_daily_compliant_caliber_independent(con):
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2026-12-04", is_limit_up=1),
        stock_row(code="000002.SZ", trade_date="2026-12-04", is_limit_up=0),
    ])
    insert_rows(con, [
        _pool_row(code="000001.SZ", trade_date="2026-12-04", limit_type="up"),
        _pool_row(code="000002.SZ", trade_date="2026-12-04", limit_type="break",
                  board_count=None),
    ], table="limit_up_pool")
    res = pool_vs_daily_flags.run(con, Context())
    assert res.metrics["overlap_pairs"] == 2
    assert res.metrics["up_divergence_rows"] == 0
    f = next(f for f in res.findings if f.kind == "pool_vs_daily_caliber")
    assert f.severity == "INFO"


def test_pool_vs_daily_limits_to_covered_codes(con):
    """未在 stock_daily 出现的池行不计入比较，避免覆盖导致的假阳性。"""
    insert_rows(con, [stock_row(code="000001.SZ", trade_date="2026-12-04",
                                is_limit_up=1)])
    insert_rows(con, [
        _pool_row(code="000001.SZ", trade_date="2026-12-04", limit_type="up"),
        _pool_row(code="000009.SZ", trade_date="2026-12-04", limit_type="up"),
    ], table="limit_up_pool")
    res = pool_vs_daily_flags.run(con, Context())
    assert res.metrics["overlap_pairs"] == 1
    assert res.metrics["overlap_codes"] == 1
    assert res.metrics["up_divergence_rows"] == 0


def test_pool_vs_daily_divergence_counts(con):
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2026-12-04", is_limit_up=0),
        stock_row(code="000002.SZ", trade_date="2026-12-04", is_limit_up=1),
    ])
    insert_rows(con, [
        _pool_row(code="000001.SZ", trade_date="2026-12-04", limit_type="up"),
        _pool_row(code="000002.SZ", trade_date="2026-12-04", limit_type="break",
                  board_count=None),
    ], table="limit_up_pool")
    res = pool_vs_daily_flags.run(con, Context())
    assert res.metrics["pool_up_only"] == 1
    assert res.metrics["daily_up_only"] == 1
    assert res.metrics["up_divergence_rows"] == 2
    assert res.metrics["up_divergence_rate"] == 1.0
    f = next(f for f in res.findings if f.kind == "pool_vs_daily_caliber")
    assert f.severity == "WARN"  # 分歧率 100% > 50%，提示口径整体错位
    assert "不得互相反推" in f.note


def test_pool_vs_daily_empty_pool_no_findings(con):
    """池表存在但为空：无交集，只写 note，不报问题。"""
    insert_rows(con, [stock_row()])
    res = pool_vs_daily_flags.run(con, Context())
    assert res.findings == []
    assert any("无同 code 同日交集" in n for n in res.notes)
