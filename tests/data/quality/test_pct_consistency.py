"""pct_chg 与 close/pre_close 一致性：合规 / 不合规 / 空串当缺失 / 停牌行排除。"""
from __future__ import annotations

from data.quality.checks import pct_consistency
from data.quality.checks.base import Context

from .conftest import insert_rows, stock_row


def test_pct_consistent(con):
    insert_rows(con, [
        stock_row(code="000001.SZ", close=10.0, pre_close=9.8, pct_chg=2.0408),
        stock_row(code="000002.SZ", close=9.0, pre_close=9.5, pct_chg=-5.2632),
    ])
    res = pct_consistency.run(con, Context())
    assert res.findings == []
    assert res.metrics["violations"] == 0


def test_pct_mismatch_flagged(con):
    insert_rows(con, [
        stock_row(code="000001.SZ", close=10.0, pre_close=9.8, pct_chg=8.0),
    ])
    res = pct_consistency.run(con, Context())
    assert len(res.findings) == 1
    f = res.findings[0]
    assert f.severity == "ERROR"
    assert f.impact["rows"] == 1
    assert f.samples and f.samples[0]["code"] == "000001.SZ"


def test_empty_string_pct_is_missing_not_mismatch(con):
    """pct_chg 存空串时必须当缺失，不能转 0 导致假不一致。"""
    insert_rows(con, [
        stock_row(code="000001.SZ", close=10.0, pre_close=9.8, pct_chg=""),
        stock_row(code="000002.SZ", close=10.0, pre_close=9.8, pct_chg="abc"),
    ])
    res = pct_consistency.run(con, Context())
    assert res.findings == []
    assert res.metrics["rows_pct_missing"] == 2


def test_suspended_rows_excluded(con):
    """停牌行 volume=0、四值相等、pct_chg 空串：不产生任何问题。"""
    insert_rows(con, [
        stock_row(code="000001.SZ", volume=0, close=9.8, pre_close=9.8,
                  open_=9.8, high=9.8, low=9.8, pct_chg=""),
    ])
    res = pct_consistency.run(con, Context())
    assert res.findings == []


def test_tolerance_boundary(con):
    """偏差 0.04pp 通过，0.06pp 报错。"""
    insert_rows(con, [
        stock_row(code="000001.SZ", close=10.0, pre_close=9.8, pct_chg=2.0808),  # +0.04
        stock_row(code="000002.SZ", close=10.0, pre_close=9.8, pct_chg=2.1008),  # +0.06
    ])
    res = pct_consistency.run(con, Context())
    assert res.metrics["violations"] == 1
    assert res.findings[0].samples[0]["code"] == "000002.SZ"
