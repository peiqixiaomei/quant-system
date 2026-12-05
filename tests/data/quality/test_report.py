"""为既有 data/quality/report.py 补测试（行数/空值率/重复主键/as_of/告警）。"""
from __future__ import annotations

import json

import pytest

from data.pipeline.landing import ContractTableMissing
from data.quality.report import build_report, profile_table, render_markdown, save_report

from .conftest import insert_rows, stock_row


def test_profile_null_rates_and_as_of(con):
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2026-12-04"),
        stock_row(code="000002.SZ", trade_date="2026-12-04", adj_factor=None),
    ])
    rep = profile_table(con, "stock_daily", trade_date="2026-12-04")
    assert rep.rows == 2
    assert rep.null_rates["adj_factor"] == 0.5
    assert rep.as_of_coverage == 1.0
    assert rep.checks["as_of_complete"] is True
    assert rep.checks["no_duplicate_pk"] is True


def test_profile_unknown_contract_table_raises(con):
    with pytest.raises(ContractTableMissing):
        profile_table(con, "not_a_table")


def test_profile_empty_table(con):
    rep = profile_table(con, "fund_flow")
    assert rep.rows == 0
    assert rep.checks["has_rows"] is False
    assert "表为空" in rep.warnings


def test_zero_volume_warning(con):
    insert_rows(con, [stock_row(volume=0)])
    rep = profile_table(con, "stock_daily")
    assert rep.checks["no_zero_volume"] is False
    assert any("成交量<=0" in w for w in rep.warnings)


def test_all_null_contract_column_warning(con):
    # turnover / adj_factor 在 report.py 里被豁免（已知源缺口），用 is_st 触发
    insert_rows(con, [stock_row(is_st=None), stock_row(code="000002.SZ", is_st=None)])
    rep = profile_table(con, "stock_daily")
    assert any("is_st" in w and "全为空" in w for w in rep.warnings)


def test_duplicate_business_key_lhb(con):
    for _ in range(2):
        con.execute(
            "INSERT INTO lhb_seat(code,trade_date,seat_name,side,buy_amount,sell_amount,as_of) "
            "VALUES('000001.SZ','2026-12-04','机构专用','buy',1.0,0.0,'2026-12-04 16:00:00')")
    con.commit()
    rep = profile_table(con, "lhb_seat", trade_date="2026-12-04")
    assert rep.duplicate_keys == 1
    assert rep.checks["no_duplicate_pk"] is False


def test_build_report_trade_date_filter(con):
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2026-12-03"),
        stock_row(code="000001.SZ", trade_date="2026-12-04"),
    ])
    rep = build_report(con, ["stock_daily"], trade_date="2026-12-04")
    assert rep["tables"][0]["rows"] == 1
    assert rep["trade_date"] == "2026-12-04"


def test_markdown_and_save_roundtrip(con, tmp_path):
    insert_rows(con, [stock_row()])
    rep = build_report(con, ["stock_daily"], trade_date="2026-12-04")
    md = render_markdown(rep)
    assert "as_of 覆盖" in md and "100.00%" in md
    paths = save_report(rep, out_dir=tmp_path, stem="q")
    data = json.loads(open(paths["json"], encoding="utf-8").read())
    assert data["tables"][0]["rows"] == 1
    assert open(paths["markdown"], encoding="utf-8").read().startswith("# 数据质量报告")
