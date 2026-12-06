"""OHLC 关系 / 四值全等 / amount-volume 量级。"""
from __future__ import annotations

from data.quality.checks import four_equal, ohlc, price_volume
from data.quality.checks.base import Context

from .conftest import insert_rows, stock_row


# ------------------------------------------------------------------ OHLC
def test_ohlc_compliant(con):
    insert_rows(con, [stock_row(high=10.5, low=9.5, open_=9.9, close=10.0)])
    res = ohlc.run(con, Context())
    assert res.findings == []


def test_ohlc_high_below_close_flagged(con):
    insert_rows(con, [stock_row(high=9.95, low=9.5, open_=9.9, close=10.0)])
    res = ohlc.run(con, Context())
    assert len(res.findings) == 1
    assert res.findings[0].kind == "ohlc_relation"
    assert res.findings[0].severity == "ERROR"


def test_ohlc_nonpositive_price_flagged(con):
    insert_rows(con, [stock_row(close=0.0, low=0.0, high=10.0)])
    res = ohlc.run(con, Context())
    kinds = {f.kind for f in res.findings}
    assert "nonpositive_price" in kinds


def test_ohlc_suspended_excluded(con):
    # 停牌行四值全等且 high<close 之类的构造不参与检查
    insert_rows(con, [stock_row(volume=0, open_=9.8, high=9.8, low=9.8, close=9.8,
                                pre_close=9.8, pct_chg="")])
    res = ohlc.run(con, Context())
    assert res.findings == []


# ------------------------------------------------------------------ 四值全等
def test_four_equal_suspended_is_fine(con):
    insert_rows(con, [stock_row(volume=0, open_=9.8, high=9.8, low=9.8, close=9.8,
                                pre_close=9.8, pct_chg="")])
    res = four_equal.run(con, Context())
    assert res.findings == []
    assert res.metrics["four_equal_suspended"] == 1


def test_four_equal_limit_board_is_fine(con):
    # 一字涨停：pre 10 → 11.00，四值相等且有量
    insert_rows(con, [stock_row(pre_close=10.0, open_=11.0, high=11.0, low=11.0,
                                close=11.0, pct_chg=10.0, is_limit_up=1)])
    res = four_equal.run(con, Context())
    assert res.findings == []
    assert res.metrics["four_equal_with_volume_at_limit"] == 1


def test_four_equal_with_volume_flagged(con):
    # 四值相等、有成交量，但收盘不在任何涨跌停价上
    insert_rows(con, [stock_row(pre_close=10.0, open_=10.3, high=10.3, low=10.3,
                                close=10.3, pct_chg=3.0)])
    res = four_equal.run(con, Context())
    assert len(res.findings) == 1
    assert res.findings[0].kind == "four_equal_with_volume"
    assert res.findings[0].severity == "WARN"


# ------------------------------------------------------------------ amount/volume
def test_price_volume_compliant(con):
    # 均价 = amount/volume = close/adj = 10.0，落在 [low,high]
    insert_rows(con, [stock_row(close=10.0, low=9.7, high=10.1, volume=1_000_000,
                                amount=10_000_000.0, adj_factor=1.0)])
    res = price_volume.run(con, Context())
    assert res.findings == []


def test_price_volume_unit_error_flagged(con):
    # 成交量按「手」写入（少 100 倍）：均价 = 1000 元，远高于当日高价。
    # 放在第 6 个交易日，避开上市首 5 日豁免。
    rows = [stock_row(trade_date=f"2026-01-{i:02d}", close=10.0, low=9.7, high=10.1,
                      volume=1_000_000, amount=10_000_000.0, adj_factor=1.0)
            for i in range(1, 6)]
    rows.append(stock_row(trade_date="2026-01-06", close=10.0, low=9.7, high=10.1,
                          volume=10_000, amount=10_000_000.0, adj_factor=1.0))
    insert_rows(con, rows)
    res = price_volume.run(con, Context())
    kinds = {f.kind for f in res.findings}
    assert "vwap_outside_daily_range" in kinds
    assert "volume_unit_error" in kinds
    assert all(f.severity == "ERROR" for f in res.findings)


def test_price_volume_adj_factor_restores_raw_price(con):
    # 前复权价 close=5.0，adj_factor=0.5 → 不复权价 10.0；均价 10.0 合规
    insert_rows(con, [stock_row(close=5.0, low=4.85, high=5.05, volume=1_000_000,
                                amount=10_000_000.0, adj_factor=0.5)])
    res = price_volume.run(con, Context())
    assert res.findings == []


def test_price_volume_skips_missing_adj(con):
    insert_rows(con, [stock_row(close=10.0, volume=1_000_000, amount=10_000_000.0,
                                adj_factor=None)])
    res = price_volume.run(con, Context())
    assert res.findings == []
    assert res.metrics["rows_skipped_no_adj"] == 1


def _new_listing_rows(n: int, bad_at: int, code="301487.SZ"):
    """构造上市首 n 个交易日；第 bad_at 天均价偏离不复权收盘 >50%（模拟新股首日）。"""
    rows = []
    for i in range(1, n + 1):
        d = f"2026-01-{i:02d}"
        vol = 10_000 if i == bad_at else 1_000_000
        rows.append(stock_row(code=code, trade_date=d, close=10.0,
                              low=9.0, high=12.0, volume=vol,
                              amount=10_000_000.0, adj_factor=1.0))
    return rows


def _anchor_row():
    """一个早于新股首行的老票，保证新股首行 > 全库最早交易日（不是左截断）。"""
    return stock_row(code="600000.SH", trade_date="2025-12-01", close=10.0,
                     low=9.0, high=12.0, volume=1_000_000,
                     amount=10_000_000.0, adj_factor=1.0)


def test_price_volume_magnitude_exempts_first_five_days(con):
    # rn=3（上市第 3 日）的偏离行：有更早的老票，说明是新股 -> 豁免
    insert_rows(con, [_anchor_row(), *_new_listing_rows(6, bad_at=3)])
    res = price_volume.run(con, Context())
    kinds = {f.kind for f in res.findings}
    assert "volume_unit_error" not in kinds
    assert res.metrics["magnitude_exempt_new_listing"] == 1
    assert any("上市首 5 个交易日豁免 1 行" in n for n in res.notes)


def test_price_volume_magnitude_flags_after_five_days(con):
    # rn=6 同样偏离 -> 不再豁免，必须报错
    insert_rows(con, [_anchor_row(), *_new_listing_rows(6, bad_at=6)])
    res = price_volume.run(con, Context())
    kinds = {f.kind for f in res.findings}
    assert "volume_unit_error" in kinds
    assert res.metrics["magnitude_exempt_new_listing"] == 0


def test_price_volume_left_truncated_code_not_exempt(con):
    # 首行即全库最早交易日 = 数据窗口左截断，不是新股：rn=3 的偏离必须报错
    rows = _new_listing_rows(6, bad_at=3, code="600000.SH")
    insert_rows(con, rows)
    res = price_volume.run(con, Context())
    kinds = {f.kind for f in res.findings}
    assert "volume_unit_error" in kinds
    assert res.metrics["magnitude_exempt_new_listing"] == 0


def test_price_volume_outside_range_not_exempt_for_new_listing(con):
    # 新股豁免只针对量级；vwap 落在当日 [low,high] 之外仍要报
    insert_rows(con, [_anchor_row(),
                      stock_row(code="301487.SZ", trade_date="2026-01-01", close=10.0,
                                low=9.0, high=10.1, volume=10_000,
                                amount=10_000_000.0, adj_factor=1.0)])
    res = price_volume.run(con, Context())
    kinds = {f.kind for f in res.findings}
    assert "vwap_outside_daily_range" in kinds
    assert "volume_unit_error" not in kinds


def test_price_volume_suspended_excluded(con):
    insert_rows(con, [stock_row(volume=0, amount=0.0, close=9.8, open_=9.8,
                                high=9.8, low=9.8, pre_close=9.8, pct_chg="")])
    res = price_volume.run(con, Context())
    assert res.findings == []
