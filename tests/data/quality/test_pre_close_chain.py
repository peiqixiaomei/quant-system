"""pre_close 链连续性：正常链 / adj 切换 / 真实断链 / prev_adj NULL / 长停牌 / 链式 pct 矛盾。"""
from __future__ import annotations

from data.quality.checks import pre_close_chain
from data.quality.checks.base import Context

from .conftest import insert_rows, stock_row


def _chain(rows):
    """rows: [(trade_date, close, pre_close, pct_chg, adj_factor)]"""
    out = []
    for date, close, pre, pct, adj in rows:
        out.append(stock_row(trade_date=date, close=close, pre_close=pre,
                             pct_chg=pct, adj_factor=adj,
                             open_=close, high=close, low=close))
    return out


def test_normal_chain_no_findings(con):
    insert_rows(con, _chain([
        ("2026-12-01", 10.0, 9.9, 1.0101, 1.0),
        ("2026-12-02", 10.5, 10.0, 5.0, 1.0),
        ("2026-12-03", 10.2, 10.5, -2.8571, 1.0),
    ]))
    res = pre_close_chain.run(con, Context())
    assert res.findings == []
    assert res.metrics["rows_checked"] == 2


def test_adj_switch_conversion_ok(con):
    """adj 变化日：pre_close 等于 prev_close*adj/prev_adj，应判 OK。"""
    insert_rows(con, _chain([
        ("2026-12-01", 10.0, 9.9, 1.0101, 0.5),
        # 除权日：prev_close=10, adj 0.5→1.0 → expected=20
        ("2026-12-02", 20.0, 20.0, 0.0, 1.0),
        ("2026-12-03", 20.4, 20.0, 2.0, 1.0),
    ]))
    res = pre_close_chain.run(con, Context())
    assert not any(f.kind == "pre_close_broken" for f in res.findings)
    assert res.metrics["adj_switch_ok_rows"] == 1


def test_adj_switch_unconverted_also_ok(con):
    """前复权序列整体重述，pre_close 等于 prev_close 也判 OK。"""
    insert_rows(con, _chain([
        ("2026-12-01", 10.0, 9.9, 1.0101, 0.5),
        ("2026-12-02", 10.05, 10.0, 0.5, 1.0),
    ]))
    res = pre_close_chain.run(con, Context())
    assert not any(f.kind == "pre_close_broken" for f in res.findings)


def test_real_broken_chain_error(con):
    """adj 未变，pre_close 不等于 prev_close → ERROR。"""
    insert_rows(con, _chain([
        ("2026-12-01", 10.0, 9.9, 1.0101, 1.0),
        ("2026-12-02", 10.0, 8.0, 25.0, 1.0),   # prev_close=10，pre_close=8
    ]))
    res = pre_close_chain.run(con, Context())
    f = next(f for f in res.findings if f.kind == "pre_close_broken")
    assert f.severity == "ERROR"
    assert f.impact["rows"] == 1
    assert f.samples[0]["expected_pre_close"] == 10.0


def test_prev_adj_null_is_info(con):
    insert_rows(con, _chain([
        ("2026-12-01", 10.0, 9.9, 1.0101, None),
        ("2026-12-02", 10.5, 10.0, 5.0, 1.0),
    ]))
    res = pre_close_chain.run(con, Context())
    f = next(f for f in res.findings if f.kind == "pre_close_undeterminable")
    assert f.severity == "INFO"
    assert not any(x.kind == "pre_close_broken" for x in res.findings)


def test_long_gap_is_info_not_error(con):
    insert_rows(con, _chain([
        ("2026-10-01", 10.0, 9.9, 1.0101, 1.0),
        ("2026-12-01", 4.0, 3.9, 2.5641, 1.0),   # 距上一交易日 61 天
    ]))
    res = pre_close_chain.run(con, Context())
    f = next(f for f in res.findings if f.kind == "pre_close_long_gap")
    assert f.severity == "INFO"
    assert not any(x.kind == "pre_close_broken" for x in res.findings)


def test_chain_pct_mismatch_error(con):
    """pre_close 对，但 close/prev_close 与 pct_chg 矛盾。"""
    insert_rows(con, _chain([
        ("2026-12-01", 10.0, 9.9, 1.0101, 1.0),
        ("2026-12-02", 9.0, 10.0, 0.5, 1.0),    # 链式 -10%，pct_chg 0.5
    ]))
    res = pre_close_chain.run(con, Context())
    f = next(f for f in res.findings if f.kind == "chain_pct_mismatch")
    assert f.severity == "ERROR"
    assert abs(f.samples[0]["chain_pct"] - (-10.0)) < 0.01


def test_adj_boundary_off_by_one_is_error_with_root_cause(con):
    """当日 adj 未变、次日 adj 变化，pre_close 却按次日因子派生 → 单列 kind 指向根因。"""
    insert_rows(con, _chain([
        ("2026-12-01", 2.10, 2.08, 0.9615, 1.0),
        # 2026-12-02 当日 adj 仍 1.0；次日 adj 1.0→0.6
        # pre_close 用了次日因子：2.10×1.0/0.6 = 3.5
        ("2026-12-02", 3.5, 3.5, 66.6667, 1.0),
        ("2026-12-03", 3.5, 3.5, 0.0, 0.6),
    ]))
    res = pre_close_chain.run(con, Context())
    f = next(f for f in res.findings
             if f.kind == "pre_close_adj_boundary_off_by_one")
    assert f.severity == "ERROR"
    assert "根因在 pre_close 派生" in f.note
    assert f.samples[0]["trade_date"] == "2026-12-02"
    assert res.metrics["adj_boundary_off_by_one_rows"] == 1
    assert not any(x.kind == "pre_close_broken" for x in res.findings)


def test_adj_boundary_using_current_factor_not_flagged(con):
    """次日 adj 变化，但 pre_close 用当日因子（正确）→ 不报。"""
    insert_rows(con, _chain([
        ("2026-12-01", 2.10, 2.08, 0.9615, 1.0),
        # 正确：pre_close == prev_close = 2.10，当日 adj 仍 1.0
        ("2026-12-02", 3.5, 2.10, 66.6667, 1.0),
        ("2026-12-03", 3.5, 3.5, 0.0, 0.6),
    ]))
    res = pre_close_chain.run(con, Context())
    assert not any(f.kind == "pre_close_adj_boundary_off_by_one" for f in res.findings)
    assert not any(f.kind == "pre_close_broken" for f in res.findings)


def test_suspended_rows_skipped(con):
    rows = _chain([
        ("2026-12-01", 10.0, 9.9, 1.0101, 1.0),
        ("2026-12-02", 10.0, 8.0, 25.0, 1.0),
    ])
    rows[1]["volume"] = 0
    insert_rows(con, rows)
    res = pre_close_chain.run(con, Context())
    assert not any(f.kind == "pre_close_broken" for f in res.findings)
