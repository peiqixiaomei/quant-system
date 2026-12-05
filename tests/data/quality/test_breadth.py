"""涨跌分布 11 档：合规 / 不合规 / 停牌行 / 空串 pct_chg。"""
from __future__ import annotations

from data.quality.checks import breadth
from data.quality.checks.base import Context

from .conftest import insert_rows, stock_row


def test_breadth_compliant(con):
    insert_rows(con, [
        stock_row(code="000001.SZ", pct_chg=-11.0, close=8.7, pre_close=9.8),
        stock_row(code="000002.SZ", pct_chg=0.5),
        stock_row(code="000003.SZ", pct_chg=12.0, close=10.98, pre_close=9.8),
    ])
    res = breadth.run(con, Context())
    assert res.findings == []
    assert res.metrics["days_scanned"] == 1
    assert res.metrics["days_bucket_sum_mismatch"] == 0


def test_breadth_bucket_boundaries_left_closed(con):
    """档位左闭右开：-10 落 <=-10，10 落 >=10，0 落 -1~1，边界都不漏。"""
    insert_rows(con, [
        stock_row(code="000001.SZ", pct_chg=-10.0, close=8.82, pre_close=9.8),
        stock_row(code="000002.SZ", pct_chg=10.0, close=10.78, pre_close=9.8),
        stock_row(code="000003.SZ", pct_chg=0.0),
    ])
    res = breadth.run(con, Context())
    assert res.findings == []
    assert res.metrics["days_bucket_sum_mismatch"] == 0


def test_breadth_bucket_gap_detected(con, monkeypatch):
    """人为删掉一个档位，验证合计 != 样本数时能报 ERROR。"""
    from data.quality.checks import breadth as mod
    monkeypatch.setattr(mod, "BUCKETS", mod.BUCKETS[:-1])  # 去掉 >=10 档
    insert_rows(con, [
        stock_row(code="000001.SZ", pct_chg=12.0, close=10.98, pre_close=9.8),
        stock_row(code="000002.SZ", pct_chg=1.0),
    ])
    res = breadth.run(con, Context())
    assert any(f.kind == "bucket_sum_mismatch" and f.severity == "ERROR"
               for f in res.findings)
    assert res.metrics["days_bucket_sum_mismatch"] == 1


def test_breadth_unparseable_pct_flagged(con):
    insert_rows(con, [
        stock_row(code="000001.SZ", pct_chg=""),       # 空串：视为缺失
        stock_row(code="000002.SZ", pct_chg=1.0),
    ])
    res = breadth.run(con, Context())
    kinds = {f.kind for f in res.findings}
    assert "unparseable_pct_chg" in kinds
    assert res.metrics["days_with_unparseable_pct"] == 1


def test_breadth_suspended_rows_excluded(con):
    """停牌行（volume=0）即使 pct_chg 为空串也不应计入样本、不报问题。"""
    insert_rows(con, [
        stock_row(code="000001.SZ", pct_chg=1.0),
        stock_row(code="000002.SZ", volume=0, pct_chg="", close=9.8,
                  open_=9.8, high=9.8, low=9.8),
    ])
    res = breadth.run(con, Context())
    assert res.findings == []
    assert res.metrics["days_with_unparseable_pct"] == 0
