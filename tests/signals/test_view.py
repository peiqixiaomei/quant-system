"""item 74 方案③：``MarketView`` 的换代码映射口径。

覆盖 ``bars`` / ``bars_window`` / ``bars_on`` / ``bar_counts`` / ``bar_count``：
切换日前后的序列拼接、``bars_window`` 两段合并到同一 key、横截面与计数不双计。
"""
from __future__ import annotations

import pytest

from signals.view import open_view

OLD = "300114.SZ"
NEW = "302132.SZ"
SWITCH = "2025-02-17"
BEFORE = ["2025-02-10", "2025-02-11", "2025-02-12", "2025-02-13", "2025-02-14"]
AFTER = ["2025-02-17", "2025-02-18", "2025-02-19", "2025-02-20"]

# 旧段（300114）按 k 重标到新段复权基准：10.00 -> 9.86265。
K = 0.986265
OLD_CLOSE = 10.0 * K


def _build(b):
    # 旧代码切换日前：真实历史（close=10.0）。
    b.flat_days(OLD, BEFORE, price=10.0)
    # 新代码切换日前的镜像行：close=20.0，用于证明被丢弃而非拼进来。
    b.flat_days(NEW, BEFORE, price=20.0)
    # 新代码切换日起：真实行情（close=11.0）。
    b.flat_days(NEW, AFTER, price=11.0)
    # 一只无关股票，横截面里应原样保留。
    b.flat_days("600001.SH", BEFORE + AFTER, price=8.0)


@pytest.fixture
def view(make_db):
    path = make_db(_build)
    v = open_view(path, AFTER[-1])
    yield v
    v.conn.close()


# ------------------------------------------------------------------ bars
def test_bars_new_code_is_one_continuous_series(view):
    rows = view.bars(NEW)
    assert [r.trade_date for r in rows] == BEFORE + AFTER
    assert {r.code for r in rows} == {NEW}
    # 切换日前取旧代码的真实行（按 k 重标），镜像行（close=20.0）被丢弃。
    assert all(r.close == pytest.approx(OLD_CLOSE) for r in rows
               if r.trade_date < SWITCH)
    assert all(r.close == 11.0 for r in rows if r.trade_date >= SWITCH)


def test_bars_old_code_aliases_to_new(view):
    rows = view.bars(OLD)
    assert [r.trade_date for r in rows] == BEFORE + AFTER
    assert {r.code for r in rows} == {NEW}


def test_bars_before_switch_still_resolves_from_old_code(make_db):
    path = make_db(_build)
    v = open_view(path, BEFORE[-1])
    try:
        rows = v.bars(NEW)
        assert [r.trade_date for r in rows] == BEFORE
        assert {r.code for r in rows} == {NEW}
    finally:
        v.conn.close()


def test_bars_limit_keeps_latest_rows(view):
    rows = view.bars(NEW, limit=2)
    assert [r.trade_date for r in rows] == AFTER[-2:]
    assert view.bars(NEW, limit=0) == []


def test_bars_rejects_end_after_as_of(view):
    with pytest.raises(ValueError):
        view.bars(NEW, end="2025-02-21")


# -------------------------------------------------------------- bars_on
def test_bars_on_before_switch_has_no_old_code(view):
    rows = view.bars_on(BEFORE[2])
    codes = [r.code for r in rows]
    assert OLD not in codes
    assert codes.count(NEW) == 1
    assert next(r for r in rows if r.code == NEW).close == pytest.approx(OLD_CLOSE)


def test_bars_on_after_switch_has_new_code_once(view):
    rows = view.bars_on(AFTER[0])
    codes = [r.code for r in rows]
    assert OLD not in codes
    assert codes.count(NEW) == 1
    assert next(r for r in rows if r.code == NEW).close == 11.0


# ---------------------------------------------------------- bars_window
def test_bars_window_merges_both_segments_into_one_key(view):
    win = view.bars_window(BEFORE[0], AFTER[-1])
    assert OLD not in win
    seq = win[NEW]
    assert [r.trade_date for r in seq] == BEFORE + AFTER
    assert all(r.code == NEW for r in seq)
    assert [r.trade_date for r in seq] == sorted(r.trade_date for r in seq)


def test_bars_window_only_before_switch(view):
    win = view.bars_window(BEFORE[0], BEFORE[-1])
    assert set(win) == {NEW, "600001.SH"}
    assert [r.trade_date for r in win[NEW]] == BEFORE


# ------------------------------------------------------ bar_counts/count
def test_bar_counts_does_not_double_count(view):
    counts = view.bar_counts(AFTER[-1])
    assert OLD not in counts
    assert counts[NEW] == len(BEFORE) + len(AFTER)
    assert counts["600001.SH"] == len(BEFORE) + len(AFTER)


def test_bar_count_matches_bar_counts(view):
    counts = view.bar_counts(AFTER[-1])
    assert view.bar_count(NEW) == counts[NEW]
    # 旧代码按别名解析到同一条序列，不另起一份计数。
    assert view.bar_count(OLD) == counts[NEW]


def test_bar_count_respects_end(view):
    assert view.bar_count(NEW, end=BEFORE[-1]) == len(BEFORE)
