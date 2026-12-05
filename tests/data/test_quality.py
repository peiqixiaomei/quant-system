"""质量报告测试：行数、空值率、日期范围、重复主键、as_of 完整性。"""
from __future__ import annotations

import json

import pandas as pd

from data.collectors import schema
from data.pipeline.landing import Landing
from data.quality.report import build_report, profile_table, render_markdown, save_report


def _seed(con, rows=None):
    rows = rows or [
        {"code": "600000.SH", "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5,
         "pre_close": 1.0, "volume": 1000, "amount": 1500.0, "pct_chg": 1.0,
         "turnover": None, "adj_factor": None, "is_limit_up": 0, "is_limit_down": 0},
        {"code": "000001.SZ", "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.2,
         "pre_close": 1.0, "volume": 900, "amount": 1200.0, "pct_chg": None,
         "turnover": None, "adj_factor": None, "is_limit_up": 0, "is_limit_down": 0},
    ]
    df = schema.finalize(pd.DataFrame(rows), "stock_daily", "2026-12-04")
    Landing(con, as_of="2026-12-04 15:30:00").write(df, "stock_daily")


def test_profile_counts_and_null_rates(con):
    _seed(con)
    report = profile_table(con, "stock_daily", trade_date="2026-12-04")
    assert report.rows == 2
    assert report.date_min == report.date_max == "2026-12-04"
    assert report.distinct_dates == 1
    assert report.null_rates["pct_chg"] == 0.5
    assert report.null_rates["turnover"] == 1.0
    assert report.duplicate_keys == 0
    assert report.as_of_missing == 0
    assert report.as_of_coverage == 1.0
    assert report.checks["as_of_complete"] is True


def test_duplicate_key_detection(con):
    # lhb_seat 契约无主键，用业务键检查重复
    for _ in range(2):
        con.execute(
            "INSERT INTO lhb_seat(code,trade_date,seat_name,side,buy_amount,sell_amount,as_of) "
            "VALUES('000066.SZ','2026-12-04','机构专用','buy',1.0,0.0,'2026-12-04 16:00:00')"
        )
    con.commit()
    report = profile_table(con, "lhb_seat", trade_date="2026-12-04")
    assert report.duplicate_keys == 1
    assert report.checks["no_duplicate_pk"] is False


def test_empty_table_report(con):
    report = profile_table(con, "fund_flow", trade_date="2026-12-04")
    assert report.rows == 0
    assert report.checks["has_rows"] is False
    assert "表为空" in report.warnings


def test_limit_flag_inconsistency_flagged(con):
    _seed(con, rows=[
        {"code": "600000.SH", "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5,
         "pre_close": 1.0, "volume": 1000, "amount": 1500.0, "pct_chg": -3.0,
         "turnover": None, "adj_factor": None, "is_limit_up": 1, "is_limit_down": 0},
    ])
    report = profile_table(con, "stock_daily", trade_date="2026-12-04")
    assert report.checks["limit_flag_consistent"] is False
    assert any("矛盾" in w for w in report.warnings)


def test_build_report_and_markdown(con):
    _seed(con)
    report = build_report(con, ["stock_daily", "fund_flow"], trade_date="2026-12-04")
    assert report["trade_date"] == "2026-12-04"
    assert len(report["tables"]) == 2
    md = render_markdown(report)
    assert "stock_daily" in md and "as_of 覆盖" in md
    assert "100.00%" in md


def test_save_report_writes_json_and_md(con, tmp_path):
    _seed(con)
    report = build_report(con, ["stock_daily"], trade_date="2026-12-04")
    paths = save_report(report, out_dir=tmp_path, stem="q")
    data = json.loads(open(paths["json"], encoding="utf-8").read())
    assert data["tables"][0]["rows"] == 2
    assert open(paths["markdown"], encoding="utf-8").read().startswith("# 数据质量报告")
