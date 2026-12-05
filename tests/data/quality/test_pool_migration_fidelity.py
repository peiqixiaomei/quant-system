"""迁移无损交叉验证：limit_up_pool vs 旧库 st_limit_stock（zt→up/dt→down/zb→break）。

五个用例：
1. 完全一致 → 无 finding
2. break 被去重合并（src_only 行同日有 dt/zt）→ INFO
3. 真丢失：src_only 行同日无 zt/dt（计数仍闭合）→ ERROR
4. 源端整日缺日：pool_only 行日期 src_day_rows=0 → INFO
5. 反例：pool_only 行日期 src_day_rows>0 → ERROR
"""
from __future__ import annotations

import sqlite3

from data.quality.checks import pool_migration_fidelity as mf
from data.quality.checks.base import Context

from .conftest import insert_rows


def _make_legacy(tmp_path, rows) -> tuple[str, str]:
    """rows: [(trade_date, kind, code)]，code 用裸 6 位（迁移前形态）。"""
    p = tmp_path / "legacy.db"
    c = sqlite3.connect(str(p))
    c.execute("CREATE TABLE st_limit_stock(id INTEGER PRIMARY KEY, "
              "trade_date TEXT, kind TEXT, code TEXT)")
    c.executemany("INSERT INTO st_limit_stock(trade_date,kind,code) VALUES(?,?,?)",
                  rows)
    c.commit()
    c.close()
    return str(p), "st_limit_stock"


def _pool_row(code, trade_date, limit_type):
    board_count = 1 if limit_type == "up" else None
    return {"code": code, "trade_date": trade_date, "limit_type": limit_type,
            "board_count": board_count, "as_of": "2026-12-04 16:00:00"}


def _ctx(tmp_path, rows):
    db, table = _make_legacy(tmp_path, rows)
    return Context(legacy_db=db, legacy_table=table)


def test_identical_sets_no_findings(con, tmp_path):
    insert_rows(con, [
        _pool_row("000001.SZ", "2026-12-04", "up"),
        _pool_row("000002.SZ", "2026-12-04", "down"),
        _pool_row("000003.SZ", "2026-12-04", "break"),
    ], table="limit_up_pool")
    ctx = _ctx(tmp_path, [
        ("2026-12-04", "zt", "000001"),
        ("2026-12-04", "dt", "000002"),
        ("2026-12-04", "zb", "000003"),
    ])
    res = mf.run(con, ctx)
    assert res.findings == []
    assert res.metrics["by_type"]["up"]["intersection"] == 1
    assert res.metrics["by_type"]["break"]["src_only"] == 0


def test_break_deduped_is_info(con, tmp_path):
    """源库同 code 同日有 zb 与 dt → 池按优先级保留 down，break 被合并。"""
    insert_rows(con, [
        _pool_row("000001.SZ", "2026-12-04", "down"),
    ], table="limit_up_pool")
    ctx = _ctx(tmp_path, [
        ("2026-12-04", "dt", "000001"),
        ("2026-12-04", "zb", "000001"),
    ])
    res = mf.run(con, ctx)
    kinds = {f.kind: f for f in res.findings}
    assert "migration_real_loss" not in kinds
    dedup = kinds["migration_dedup_merge"]
    assert dedup.severity == "INFO"
    assert dedup.impact["by_type"]["break"] == 1
    assert dedup.samples[0]["same_day_src_kinds"] == ["dt"]


def test_break_real_loss_is_error(con, tmp_path):
    """src_only break 行同日无 zt/dt：计数闭合但成员关系不成立 → ERROR。"""
    insert_rows(con, [
        _pool_row("000001.SZ", "2026-12-04", "up"),
    ], table="limit_up_pool")
    ctx = _ctx(tmp_path, [
        ("2026-12-04", "zt", "000001"),
        # 源库有 zb 000009，但池里没有，同日也没有 zt/dt 可解释
        ("2026-12-04", "zb", "000009"),
    ])
    res = mf.run(con, ctx)
    # 计数闭合仍成立（集合减法恒等）
    assert res.metrics["by_type"]["break"]["src"] == 1
    assert res.metrics["by_type"]["break"]["src_only"] == 1
    assert res.metrics["by_type"]["break"]["intersection"] == 0
    f = next(f for f in res.findings if f.kind == "migration_real_loss")
    assert f.severity == "ERROR"
    assert f.samples[0]["code"] == "000009.SZ"
    assert f.samples[0]["same_day_src_kinds"] == []


def test_pool_only_on_source_gap_day_is_info(con, tmp_path):
    """pool_only 行日期源库整日无数据 → INFO（源端缺日，非迁移丢失）。"""
    insert_rows(con, [
        _pool_row("000001.SZ", "2026-12-03", "up"),
        _pool_row("000002.SZ", "2026-12-03", "down"),
        _pool_row("000003.SZ", "2026-12-03", "break"),
        _pool_row("000004.SZ", "2026-12-04", "up"),
    ], table="limit_up_pool")
    ctx = _ctx(tmp_path, [
        ("2026-12-04", "zt", "000004"),
        # 2026-12-03 源库整日无数据
    ])
    res = mf.run(con, ctx)
    kinds = {f.kind: f for f in res.findings}
    assert "migration_pool_only_unexplained" not in kinds
    gap = kinds["migration_source_gap_day"]
    assert gap.severity == "INFO"
    assert gap.impact["dates"] == ["2026-12-03"]
    assert res.metrics["source_gap_dates"]["2026-12-03"] == {
        "up": 1, "down": 1, "break": 1}
    assert "5217" in gap.note


def test_pool_only_on_day_with_source_data_is_error(con, tmp_path):
    """反例：pool_only 行日期源库有数据 → 必须 ERROR。"""
    insert_rows(con, [
        _pool_row("000001.SZ", "2026-12-04", "up"),
        _pool_row("000009.SZ", "2026-12-04", "up"),
    ], table="limit_up_pool")
    ctx = _ctx(tmp_path, [
        ("2026-12-04", "zt", "000001"),
    ])
    res = mf.run(con, ctx)
    f = next(f for f in res.findings if f.kind == "migration_pool_only_unexplained")
    assert f.severity == "ERROR"
    assert f.samples[0]["code"] == "000009.SZ"
    assert f.samples[0]["src_day_rows"] == 1


def test_legacy_missing_skips(con, tmp_path):
    insert_rows(con, [_pool_row("000001.SZ", "2026-12-04", "up")],
                table="limit_up_pool")
    res = mf.run(con, Context(legacy_db=str(tmp_path / "nope.db"),
                              legacy_table="st_limit_stock"))
    assert res.skipped
