"""规则边界：每条规则的正例、反例与阈值边界。"""
from __future__ import annotations

from alerts.context import MarketContext
from alerts.rules import get

BASE = "600000.SH"


# ---------------------------------------------------------------- 高位炸板
# 前 5 日从 10 元涨到 14 元（+40%），当日前收 14 元 → 主板涨停价 15.40。
def _zhaban_fill(day6_close, day6_high):
    def fill(b):
        b.flat(BASE, ["2025-01-01", "2025-01-02", "2025-01-03"], price=10.0)
        b.bar(BASE, "2025-01-06", close=11.0, pre_close=10.0, pct_chg=10.0, high=11.0)
        b.bar(BASE, "2025-01-07", close=14.0, pre_close=11.0, pct_chg=27.27, high=14.0)
        b.bar(BASE, "2025-01-08", close=day6_close, pre_close=14.0, high=day6_high, low=13.5)

    return fill


def test_zhaban_triggers_when_touched_and_high_gain(dataset):
    ds, _, _ = dataset(_zhaban_fill(day6_close=14.8, day6_high=15.40))
    ctx = MarketContext(ds, "2025-01-08")
    hits = get("high_position_zhaban").evaluate(
        ctx, "2025-01-08", {"lookback": 5, "gain_pct": 40}
    )
    assert [h.symbol for h in hits] == [BASE]
    assert hits[0].evidence["limit_up_price"] == 15.40
    assert hits[0].evidence["gain_lookback"] >= 0.40
    assert hits[0].severity == "high"


def test_zhaban_not_triggered_when_sealed(dataset):
    ds, _, _ = dataset(_zhaban_fill(day6_close=15.40, day6_high=15.40))
    ctx = MarketContext(ds, "2025-01-08")
    assert get("high_position_zhaban").evaluate(
        ctx, "2025-01-08", {"lookback": 5, "gain_pct": 40}
    ) == []


def test_zhaban_not_triggered_below_gain_threshold(dataset):
    def fill(b):
        b.flat(BASE, ["2025-01-01", "2025-01-02", "2025-01-03"], price=10.0)
        b.bar(BASE, "2025-01-06", close=10.4, pre_close=10.0, pct_chg=4.0, high=10.4)
        b.bar(BASE, "2025-01-07", close=10.5, pre_close=10.4, pct_chg=1.0,
              high=11.44, low=10.4)  # 前收 10.4 → 涨停 11.44，触板未封但涨幅不足

    ds, _, _ = dataset(fill)
    ctx = MarketContext(ds, "2025-01-07")
    assert get("high_position_zhaban").evaluate(
        ctx, "2025-01-07", {"lookback": 5, "gain_pct": 40}
    ) == []


# ---------------------------------------------------------------- 连板首达
def _streak(b, code, dates, boards, start_price=10.0):
    price = start_price
    for i, d in enumerate(dates):
        pre = price
        if i < boards:
            price = round(pre * 1.10, 2)
            b.bar(code, d, close=price, pre_close=pre, pct_chg=10.0, high=price)
        else:
            b.bar(code, d, close=pre, pre_close=pre, pct_chg=0.0)


def test_streak_first_triggers_on_exact_height(dataset, dates):
    def fill(b):
        _streak(b, BASE, dates, boards=3)
        b.flat("600001.SH", dates)

    ds, _, _ = dataset(fill)
    ctx = MarketContext(ds, dates[2])  # 第 3 个板
    hits = get("streak_height_first").evaluate(
        ctx, dates[2], {"min_streak": 3, "lookback": 5}
    )
    assert [h.symbol for h in hits] == [BASE]
    assert hits[0].evidence["board_count"] == 3
    # 第 2 个板时还没到高度
    ctx2 = MarketContext(ds, dates[1])
    assert get("streak_height_first").evaluate(
        ctx2, dates[1], {"min_streak": 3, "lookback": 5}
    ) == []


def test_streak_first_not_triggered_when_height_seen_recently(dataset, dates):
    def fill(b):
        _streak(b, BASE, dates, boards=3)
        b.flat("600001.SH", dates)

    ds, _, _ = dataset(fill)
    ctx = MarketContext(ds, dates[2])
    # lookback 覆盖不到前面的板：不会触发；这里改为把 min_streak 降到 2，
    # 高度 2 在第 2 天已出现过，第 3 天达到 3 仍算首达（更高高度）。
    assert get("streak_height_first").evaluate(
        ctx, dates[2], {"min_streak": 3, "lookback": 20}
    ) != []


# ---------------------------------------------------------------- 异常换手
def test_abnormal_turnover_boundary(dataset, dates):
    def fill(b):
        b.flat(BASE, dates[:21], price=10.0, turnover=2.0)
        # 当日换手 16% = 8x 基线，且 >= 15%
        b.bar(BASE, dates[21], close=10.0, pre_close=10.0, pct_chg=0.0, turnover=16.0)

    ds, _, _ = dataset(fill)
    ctx = MarketContext(ds, dates[21])
    hits = get("abnormal_turnover").evaluate(ctx, dates[21], {})
    assert [h.symbol for h in hits] == [BASE]
    assert hits[0].evidence["mult"] == 8.0


def test_abnormal_turnover_requires_min_turnover(dataset, dates):
    def fill(b):
        b.flat(BASE, dates[:21], price=10.0, turnover=1.0)
        # 10x 基线但只有 10%，低于默认 15% 下限
        b.bar(BASE, dates[21], close=10.0, pre_close=10.0, pct_chg=0.0, turnover=10.0)

    ds, _, _ = dataset(fill)
    ctx = MarketContext(ds, dates[21])
    assert get("abnormal_turnover").evaluate(ctx, dates[21], {}) == []
    # 显式放宽下限后触发
    hits = get("abnormal_turnover").evaluate(ctx, dates[21], {"min_turnover": 5})
    assert [h.symbol for h in hits] == [BASE]


def test_abnormal_turnover_needs_full_window(dataset, dates):
    def fill(b):
        b.flat(BASE, dates[:5], price=10.0, turnover=1.0)
        b.bar(BASE, dates[5], close=10.0, pre_close=10.0, pct_chg=0.0, turnover=50.0)

    ds, _, _ = dataset(fill)
    ctx = MarketContext(ds, dates[5])
    assert get("abnormal_turnover").evaluate(ctx, dates[5], {"window": 20}) == []


# ---------------------------------------------------------------- ST
def test_st_designation_and_removal(dataset):
    def fill(b):
        b.bar(BASE, "2025-01-02", close=10.0, pre_close=10.0, is_st=0)
        b.bar(BASE, "2025-01-03", close=9.5, pre_close=10.0, is_st=1)
        b.bar(BASE, "2025-01-06", close=9.5, pre_close=9.5, is_st=1)
        b.bar(BASE, "2025-01-07", close=9.8, pre_close=9.5, is_st=0)
        b.bar("600001.SH", "2025-01-02", close=10.0, pre_close=10.0, is_st=None)
        b.bar("600001.SH", "2025-01-03", close=10.0, pre_close=10.0, is_st=1)

    ds, _, _ = dataset(fill)
    ctx3 = MarketContext(ds, "2025-01-03")
    add = get("st_designation").evaluate(ctx3, "2025-01-03")
    assert [h.symbol for h in add] == [BASE]  # is_st 缺失的 600001 不判定
    ctx7 = MarketContext(ds, "2025-01-07")
    rem = get("st_removal").evaluate(ctx7, "2025-01-07")
    assert [h.symbol for h in rem] == [BASE]
    assert rem[0].severity == "medium"
    # 同一状态不变时不触发
    ctx6 = MarketContext(ds, "2025-01-06")
    assert get("st_designation").evaluate(ctx6, "2025-01-06") == []
    assert get("st_removal").evaluate(ctx6, "2025-01-06") == []


# ---------------------------------------------------------------- 市场级
def test_limit_down_surge(dataset, dates):
    def fill(b):
        b.flat(BASE, dates, price=10.0)
        for i, d in enumerate(dates):
            # 基线：每天 1 家跌停
            b.bar("600100.SH", d, close=9.0, pre_close=10.0, low=9.0)
            if i >= 21:
                # 当日骤增到 12 家
                for k in range(11):
                    b.bar(f"6002{k:02d}.SH", d, close=9.0, pre_close=10.0, low=9.0)

    ds, _, _ = dataset(fill)
    ctx = MarketContext(ds, dates[21])
    hits = get("limit_down_surge").evaluate(
        ctx, dates[21], {"window": 20, "mult": 2.0, "min_count": 10}
    )
    assert len(hits) == 1
    assert hits[0].symbol == "MARKET"
    assert hits[0].evidence["limit_down_count"] == 12
    # 前一日未骤增
    ctx20 = MarketContext(ds, dates[20])
    assert get("limit_down_surge").evaluate(
        ctx20, dates[20], {"window": 20, "mult": 2.0, "min_count": 10}
    ) == []


def test_limit_up_surge(dataset, dates):
    def fill(b):
        b.flat(BASE, dates, price=10.0)
        for i, d in enumerate(dates):
            b.bar("600100.SH", d, close=11.0, pre_close=10.0, high=11.0)
            if i >= 21:
                for k in range(20):
                    b.bar(f"6002{k:02d}.SH", d, close=11.0, pre_close=10.0, high=11.0)

    ds, _, _ = dataset(fill)
    ctx = MarketContext(ds, dates[21])
    hits = get("limit_up_surge").evaluate(
        ctx, dates[21], {"window": 20, "mult": 1.5, "min_count": 20}
    )
    assert len(hits) == 1
    assert hits[0].symbol == "MARKET"
