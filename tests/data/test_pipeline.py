"""落地器测试：as_of 自动写、缺失 NULL、幂等 UPSERT、契约缺表报错。"""
from __future__ import annotations

import pandas as pd
import pytest

from data.collectors import schema
from data.pipeline.landing import ContractTableMissing, Landing, table_stats


def _daily_df(codes=("600000.SH", "000001.SZ")):
    rows = []
    for i, code in enumerate(codes):
        rows.append({
            "code": code, "open": 1.0 + i, "high": 2.0, "low": 0.5, "close": 1.5,
            "pre_close": 1.0, "volume": 1000 + i, "amount": 1500.0, "pct_chg": 1.0,
            "turnover": None, "adj_factor": None, "is_limit_up": 0, "is_limit_down": 0,
        })
    return schema.finalize(pd.DataFrame(rows), "stock_daily", "2026-12-04")


def test_write_sets_as_of_on_every_row(con):
    result = Landing(con, as_of="2026-12-04 15:30:00").write(_daily_df(), "stock_daily")
    assert result.rows_written == 2
    as_of = con.execute("SELECT DISTINCT as_of FROM stock_daily").fetchall()
    assert [r[0] for r in as_of] == ["2026-12-04 15:30:00"]
    missing = con.execute("SELECT COUNT(*) FROM stock_daily WHERE as_of IS NULL").fetchone()[0]
    assert missing == 0


def test_missing_values_stay_null_not_zero(con):
    Landing(con).write(_daily_df(), "stock_daily")
    row = con.execute(
        "SELECT turnover, adj_factor FROM stock_daily WHERE code='600000.SH'"
    ).fetchone()
    assert row[0] is None
    assert row[1] is None


def test_upsert_is_idempotent(con):
    lander = Landing(con, as_of="2026-12-04 15:30:00")
    lander.write(_daily_df(), "stock_daily")
    lander.write(_daily_df(), "stock_daily")
    assert con.execute("SELECT COUNT(*) FROM stock_daily").fetchone()[0] == 2
    assert con.execute("SELECT COUNT(*) FROM stock_daily WHERE code='600000.SH'").fetchone()[0] == 1


def test_upsert_updates_changed_values(con):
    lander = Landing(con, as_of="2026-12-04 15:30:00")
    lander.write(_daily_df(), "stock_daily")
    changed = _daily_df()
    changed.loc[0, "close"] = 9.99
    lander.write(changed, "stock_daily")
    close = con.execute("SELECT close FROM stock_daily WHERE code='600000.SH'").fetchone()[0]
    assert close == pytest.approx(9.99)


def test_empty_frame_is_noop(con):
    result = Landing(con).write(schema.empty("stock_daily"), "stock_daily")
    assert result.rows_written == 0
    assert con.execute("SELECT COUNT(*) FROM stock_daily").fetchone()[0] == 0


def test_missing_contract_table_raises(con):
    with pytest.raises(ContractTableMissing):
        Landing(con).write(pd.DataFrame(), "stock_fina")


def test_lhb_seat_replace_by_business_key(con):
    df = pd.DataFrame([
        {"code": "000066.SZ", "seat_name": "机构专用", "buy_amount": 1.0,
         "sell_amount": 0.0, "side": "buy"},
        {"code": "000066.SZ", "seat_name": "深股通专用", "buy_amount": 2.0,
         "sell_amount": 0.0, "side": "buy"},
    ])
    df = schema.finalize(df, "lhb_seat", "2026-12-04")
    lander = Landing(con, as_of="2026-12-04 16:00:00")
    lander.write(df, "lhb_seat")
    lander.write(df, "lhb_seat")  # 重跑不应翻倍
    assert con.execute("SELECT COUNT(*) FROM lhb_seat").fetchone()[0] == 2


def test_table_stats(con):
    Landing(con, as_of="2026-12-04 15:30:00").write(_daily_df(), "stock_daily")
    stats = table_stats(con, "stock_daily", "2026-12-04")
    assert stats["rows"] == 2
    assert stats["date_min"] == stats["date_max"] == "2026-12-04"
    assert stats["as_of_missing"] == 0


def test_columns_missing_raises(con):
    df = pd.DataFrame({"code": ["600000.SH"]})
    with pytest.raises(ValueError):
        Landing(con).write(df, "stock_daily")
