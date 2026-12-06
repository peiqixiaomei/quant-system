"""引擎：防未来函数、幂等落库、单规则失败隔离。"""
from __future__ import annotations

import sqlite3

import pytest

from alerts.base import AsOfViolation, Rule, RuleSpec
from alerts.context import Dataset, MarketContext
from alerts.engine import AlertStore, run_day, run_range
from alerts.rules import get

BASE = "600000.SH"


def test_engine_never_reads_future_data(dataset, dates):
    """在 T 日评估，与「把 T 之后的数据全部删掉再评估」结果必须完全一致。"""
    def fill(b):
        b.flat(BASE, dates[:20], price=10.0)
        b.bar(BASE, dates[20], close=11.0, pre_close=10.0, pct_chg=10.0, high=11.0)

    ds, _, path = dataset(fill)
    t = dates[19]
    before = run_day(ds, t).to_dict()

    # 物理删除 T 之后的数据，重建 Dataset
    conn = sqlite3.connect(path)
    conn.execute("DELETE FROM stock_daily WHERE trade_date > ?", (t,))
    conn.commit()
    conn.close()
    truncated = Dataset.from_sqlite(path)
    after = run_day(truncated, t).to_dict()

    assert before["alerts"] == after["alerts"]
    assert before["counts_by_rule"] == after["counts_by_rule"]


def test_context_raises_on_future_access(dataset, dates):
    ds, _, _ = dataset()
    ctx = MarketContext(ds, dates[5])
    with pytest.raises(AsOfViolation):
        ctx.bars(dates[6])


def test_run_day_is_idempotent_in_store(dataset, dates, tmp_path):
    def fill(b):
        b.flat(BASE, dates[:21], price=10.0, turnover=2.0)
        b.bar(BASE, dates[21], close=10.0, pre_close=10.0, pct_chg=0.0, turnover=16.0)

    ds, _, _ = dataset(fill)
    t = dates[21]
    db = tmp_path / "alerts.db"
    result = run_day(ds, t)
    assert result.alerts  # 至少异常换手命中

    with AlertStore(db) as store:
        store.save_day(result)
        first = store.query(trade_date=t)
        store.save_day(result)  # 同一天重跑
        second = store.query(trade_date=t)

    assert first == second
    assert len(first) == len(result.alerts)
    # 重跑生成同一 alert_id
    assert {r["alert_id"] for r in first} == {r["alert_id"] for r in second}


def test_store_removes_stale_alerts_when_params_change(dataset, dates, tmp_path):
    def fill(b):
        b.flat(BASE, dates[:21], price=10.0, turnover=2.0)
        b.bar(BASE, dates[21], close=10.0, pre_close=10.0, pct_chg=0.0, turnover=16.0)

    ds, _, _ = dataset(fill)
    t = dates[21]
    db = tmp_path / "alerts.db"
    loose = run_day(
        ds, t, rule_ids=["abnormal_turnover"],
        overrides={"abnormal_turnover": {"min_turnover": 5}},
    )
    strict = run_day(
        ds, t, rule_ids=["abnormal_turnover"],
        overrides={"abnormal_turnover": {"min_turnover": 50}},
    )
    assert loose.alerts and not strict.alerts
    with AlertStore(db) as store:
        store.save_day(loose, [get("abnormal_turnover")])
        assert store.query(trade_date=t)
        store.save_day(strict, [get("abnormal_turnover")])
        assert store.query(trade_date=t) == []


def test_rule_error_is_isolated(dataset, dates):
    class Boom(Rule):
        spec = RuleSpec(
            id="boom", name="boom", version="1.0.0", severity="low",
            condition="always", why="test",
            inputs=({"dataset": "stock_daily", "fields": ["close"]},),
            params={}, as_of_rule="a",
        )

        def scan(self, ctx, trade_date, params):
            raise RuntimeError("kaboom")

    ds, _, _ = dataset()
    result = run_day(ds, dates[5], rules=[get("abnormal_turnover"), Boom()])
    assert "boom" in result.errors
    assert "abnormal_turnover" in result.rule_params  # 其它规则照常执行


def test_run_range_covers_each_day(dataset, dates):
    ds, _, _ = dataset()
    days = run_range(ds, dates[5], dates[8])
    assert [d.trade_date for d in days] == dates[5:9]


def test_run_day_on_non_trading_day(dataset, dates):
    ds, _, _ = dataset()
    result = run_day(ds, "2025-02-01")  # 周六
    assert result.alerts == []
    assert "*" in result.errors
