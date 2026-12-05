"""涨跌停判定：合规 / 标记不符 / 越过板别上限 / 停牌排除 / ST 降级 / 复牌 INFO。"""
from __future__ import annotations

import pytest

from data.quality.checks import limit
from data.quality.checks.base import Context

from .conftest import insert_rows, stock_row


def test_limit_flags_consistent(con):
    # 主板 10% 涨停：pre_close 10 → 11.00，收盘即最高
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2026-12-01", pre_close=9.0,
                  close=9.0, pct_chg=0.0, open_=9.0, high=9.0, low=9.0),
        stock_row(code="000001.SZ", trade_date="2026-12-02", pre_close=10.0,
                  close=11.0, open_=10.2, high=11.0, low=10.1,
                  pct_chg=10.0, is_limit_up=1),
    ])
    res = limit.run(con, Context())
    assert res.findings == []
    assert res.metrics["flag_mismatch_rows"] == 0


def test_limit_flag_mismatch_flagged(con):
    # 标记涨停但收盘远未到涨停价
    insert_rows(con, [
        stock_row(code="000001.SZ", trade_date="2026-12-01", pre_close=9.0, close=9.0,
                  pct_chg=0.0, open_=9.0, high=9.0, low=9.0),
        stock_row(code="000001.SZ", trade_date="2026-12-02", pre_close=10.0,
                  close=10.5, open_=10.2, high=10.6, low=10.1,
                  pct_chg=5.0, is_limit_up=1),
    ])
    res = limit.run(con, Context())
    kinds = {f.kind: f for f in res.findings}
    assert "limit_flag_vs_price" in kinds
    assert kinds["limit_flag_vs_price"].severity == "ERROR"


def test_pct_beyond_band_non_st_error(con):
    # 第 6 个交易日起仍出现 -25% 跌幅（主板非 ST）
    rows = []
    price = 10.0
    for i in range(1, 7):
        d = f"2026-11-{20 + i:02d}"
        rows.append(stock_row(code="000001.SZ", trade_date=d, pre_close=price,
                              close=price, pct_chg=0.0, open_=price,
                              high=price, low=price))
    rows.append(stock_row(code="000001.SZ", trade_date="2026-12-01",
                          pre_close=10.0, close=7.5, open_=7.6, high=7.7,
                          low=7.4, pct_chg=-25.0))
    insert_rows(con, rows)
    res = limit.run(con, Context())
    f = next(f for f in res.findings if f.kind == "pct_beyond_band")
    assert f.severity == "ERROR"
    assert f.impact["rows"] == 1


def _st_beyond_rows(last_date="2026-12-01", code="600001.SH"):
    """沪市主板 ST，用于退市整理期降级逻辑。

    2026-07-06 起沪深主板 ST 同断点放宽到 10%，故取 +13% 才算越过板别上限。
    """
    rows = []
    for i in range(1, 7):
        rows.append(stock_row(code=code, trade_date=f"2026-11-{20 + i:02d}",
                              pre_close=10.0, close=10.0, pct_chg=0.0,
                              open_=10.0, high=10.0, low=10.0, is_st=1))
    rows.append(stock_row(code=code, trade_date=last_date, pre_close=10.0,
                          close=11.3, open_=10.5, high=11.3, low=10.4,
                          pct_chg=13.0, is_st=1))
    return rows


def test_st_beyond_band_downgraded_to_warn(con):
    insert_rows(con, _st_beyond_rows())
    res = limit.run(con, Context())
    f = next(f for f in res.findings if f.kind == "pct_beyond_st_band")
    assert f.severity == "WARN"


def test_st_beyond_band_no_period_file_stays_warn(con):
    """未提供 --delist-period-file：ST 越界全部 WARN，并给出两个分项数字。"""
    insert_rows(con, _st_beyond_rows())
    res = limit.run(con, Context())
    assert res.metrics["delist_period_file_provided"] is False
    assert res.metrics["beyond_band_st_rows"] == 1
    assert res.metrics["beyond_band_st_delist_period_rows"] == 0
    assert not any(f.kind == "pct_beyond_st_band_delist_period" for f in res.findings)
    f = next(f for f in res.findings if f.kind == "pct_beyond_st_band")
    assert "命中退市整理期降级 0 行" in f.message
    assert "无法确认" in f.message


def test_st_beyond_band_in_delist_period_is_info(con, tmp_path):
    """提供区间且命中 → INFO，kind 为 pct_beyond_st_band_delist_period。"""
    insert_rows(con, _st_beyond_rows())
    p = tmp_path / "periods.csv"
    p.write_text("code,start_date,end_date\n600001.SH,2026-11-30,2026-12-05\n",
                 encoding="utf-8")
    res = limit.run(con, Context(delist_period_file=str(p)))
    assert not any(f.kind == "pct_beyond_st_band" for f in res.findings)
    f = next(f for f in res.findings if f.kind == "pct_beyond_st_band_delist_period")
    assert f.severity == "INFO"
    assert "退市整理期" in f.note
    assert res.metrics["beyond_band_st_delist_period_rows"] == 1
    assert res.metrics["beyond_band_st_rows"] == 0


def test_st_beyond_band_outside_declared_period_stays_warn(con, tmp_path):
    """提供区间但未命中 → 仍 WARN，一条不放。"""
    insert_rows(con, _st_beyond_rows())
    p = tmp_path / "periods.json"
    p.write_text('[{"code":"600001.SH","start_date":"2026-10-01",'
                 '"end_date":"2026-10-31"}]', encoding="utf-8")
    res = limit.run(con, Context(delist_period_file=str(p)))
    f = next(f for f in res.findings if f.kind == "pct_beyond_st_band")
    assert f.severity == "WARN"
    assert res.metrics["beyond_band_st_rows"] == 1
    assert res.metrics["beyond_band_st_delist_period_rows"] == 0
    assert "命中退市整理期降级 0 行" in f.message


def test_delist_period_boundaries_inclusive(con, tmp_path):
    """区间首尾日都命中（含首尾）。越界行 trade_date=2026-12-01。"""
    insert_rows(con, _st_beyond_rows(last_date="2026-12-01"))
    # 命中起始日
    p1 = tmp_path / "p_start.csv"
    p1.write_text("code,start_date,end_date\n600001.SH,2026-12-01,2026-12-05\n",
                  encoding="utf-8")
    res = limit.run(con, Context(delist_period_file=str(p1)))
    assert res.metrics["beyond_band_st_delist_period_rows"] == 1
    assert res.metrics["beyond_band_st_rows"] == 0
    # 命中结束日
    p2 = tmp_path / "p_end.csv"
    p2.write_text("code,start_date,end_date\n600001.SH,2026-11-01,2026-12-01\n",
                  encoding="utf-8")
    res = limit.run(con, Context(delist_period_file=str(p2)))
    assert res.metrics["beyond_band_st_delist_period_rows"] == 1
    assert res.metrics["beyond_band_st_rows"] == 0
    # 起始日次日才开始 → 未命中
    p3 = tmp_path / "p_late.csv"
    p3.write_text("code,start_date,end_date\n600001.SH,2026-12-02,2026-12-05\n",
                  encoding="utf-8")
    res = limit.run(con, Context(delist_period_file=str(p3)))
    assert res.metrics["beyond_band_st_delist_period_rows"] == 0


# ---------------------------------------------------------------- _band 日期感知
@pytest.mark.parametrize("code,is_st,trade_date,expected", [
    # 深市主板 ST：断点两侧
    ("000001.SZ", True, "2026-07-03", 5.0),
    ("000001.SZ", True, "2026-07-06", 10.0),
    # 沪市主板 ST：与深市同断点
    ("600001.SH", True, "2026-07-03", 5.0),
    ("600001.SH", True, "2026-07-06", 10.0),
    # 非 ST 主板
    ("000001.SZ", False, "2026-07-03", 10.0),
    ("600001.SH", False, "2026-07-06", 10.0),
    # 创业板 / 科创板
    ("300001.SZ", True, "2026-07-03", 20.0),
    ("301001.SZ", False, "2026-07-06", 20.0),
    ("302001.SZ", True, "2026-07-06", 20.0),
    ("688001.SH", False, "2026-07-03", 20.0),
    ("689001.SH", False, "2026-07-03", 20.0),
    # 北交所
    ("830001.BJ", True, "2026-07-03", 30.0),
    ("920001.BJ", False, "2026-07-06", 30.0),
])
def test_band_date_aware(code, is_st, trade_date, expected):
    assert limit._band(code, is_st, trade_date) == expected


def _st_nine_pct_rows(last_date: str) -> list[dict]:
    """深市主板 ST，6 个平盘交易日后一天涨 9%。"""
    rows = [stock_row(code="000001.SZ", trade_date=f"2026-06-{d:02d}",
                      pre_close=10.0, close=10.0, pct_chg=0.0,
                      open_=10.0, high=10.0, low=10.0, is_st=1)
            for d in (19, 22, 23, 24, 25, 26)]
    rows.append(stock_row(code="000001.SZ", trade_date=last_date, pre_close=10.0,
                          close=10.9, open_=10.5, high=10.9, low=10.4,
                          pct_chg=9.0, is_st=1))
    return rows


def test_st_beyond_band_before_widen_date_still_flagged(con):
    """断点前深市主板 ST：9% 越过 5% 上限，仍应报越界。"""
    insert_rows(con, _st_nine_pct_rows("2026-07-03"))
    res = limit.run(con, Context())
    assert res.metrics["beyond_band_st_rows"] == 1
    f = next(f for f in res.findings if f.kind == "pct_beyond_st_band")
    assert f.impact["rows"] == 1


def test_st_beyond_band_after_widen_date_not_flagged(con):
    """断点后深市主板 ST：band 为 10%，9% 不再越界（旧口径会报 1 行）。"""
    insert_rows(con, _st_nine_pct_rows("2026-07-06"))
    res = limit.run(con, Context())
    assert res.metrics["beyond_band_st_rows"] == 0
    assert not any(f.kind == "pct_beyond_st_band" for f in res.findings)


def test_resume_after_long_suspension_is_info(con):
    # 停牌 30 天后复牌首日跌 60%：属真实行情，INFO 而非 ERROR
    rows = [stock_row(code="000001.SZ", trade_date=f"2026-09-{10 + i:02d}",
                      pre_close=10.0, close=10.0, pct_chg=0.0,
                      open_=10.0, high=10.0, low=10.0) for i in range(6)]
    rows += [
        stock_row(code="000001.SZ", trade_date="2026-10-01", pre_close=10.0,
                  close=10.0, pct_chg=0.0, open_=10.0, high=10.0, low=10.0),
        stock_row(code="000001.SZ", trade_date="2026-11-15", pre_close=10.0,
                  close=4.0, open_=4.1, high=4.2, low=3.9, pct_chg=-60.0),
    ]
    insert_rows(con, rows)
    res = limit.run(con, Context())
    kinds = {f.kind: f for f in res.findings}
    assert "resume_after_suspension" in kinds
    assert kinds["resume_after_suspension"].severity == "INFO"
    assert "pct_beyond_band" not in kinds


def test_suspended_rows_excluded(con):
    insert_rows(con, [
        stock_row(code="000001.SZ", volume=0, close=9.8, pre_close=9.8,
                  open_=9.8, high=9.8, low=9.8, pct_chg=""),
    ])
    res = limit.run(con, Context())
    assert res.findings == []


def test_ipo_first_five_days_excluded(con):
    """注册制新股前 5 个交易日无涨跌幅限制，不应报越界。"""
    insert_rows(con, [
        stock_row(code="001234.SZ", trade_date="2026-11-30", pre_close=10.0,
                  close=15.0, open_=12.0, high=15.0, low=11.0, pct_chg=50.0),
        stock_row(code="001234.SZ", trade_date="2026-12-01", pre_close=15.0,
                  close=18.0, open_=15.5, high=18.0, low=15.0, pct_chg=20.0),
    ])
    res = limit.run(con, Context())
    assert not any(f.kind == "pct_beyond_band" for f in res.findings)


# ---------------------------------------------------------------- band_model_stale
def _st_stale_row(code="000001.SZ", trade_date="2026-07-06", pre_close=10.0,
                  high=10.8, close=10.5):
    return stock_row(code=code, trade_date=trade_date, pre_close=pre_close,
                     close=close, open_=pre_close, high=high, low=pre_close,
                     is_st=1, adj_factor=1.0)


def _stale_finding(res, kind="band_model_stale"):
    return next((f for f in res.findings if f.kind == kind), None)


def test_band_stale_old_band_5pct_ok(con):
    """断点前：2026-07-03 high 恰好封在 5% 限价 → 不报。"""
    insert_rows(con, [_st_stale_row(trade_date="2026-07-03", pre_close=10.0,
                                    high=10.5, close=10.5)])
    res = limit.run(con, Context())
    assert _stale_finding(res) is None
    assert res.metrics["band_model_stale_rows"] == 0


def test_band_stale_new_band_within_10pct_not_reported(con):
    """断点后：2026-07-06 high 越过 5% 但 ≤10% → 当日板幅已是 10%，不报 stale。"""
    insert_rows(con, [_st_stale_row(trade_date="2026-07-06", high=10.8)])
    res = limit.run(con, Context())
    assert _stale_finding(res) is None
    assert _stale_finding(res, "band_model_impossible") is None
    assert res.metrics["band_model_stale_rows"] == 0
    assert res.metrics["band_model_stale_candidate_rows"] == 1
    assert res.metrics["band_model_impossible_rows"] == 0


def test_band_stale_impossible_is_error(con):
    """high 越过当日 10% 上限 → ERROR。"""
    insert_rows(con, [_st_stale_row(trade_date="2026-07-06", high=11.2,
                                    close=11.2)])
    res = limit.run(con, Context())
    f = _stale_finding(res, "band_model_impossible")
    assert f is not None and f.severity == "ERROR"
    assert _stale_finding(res) is None
    assert res.metrics["band_model_impossible_rows"] == 1


def test_band_stale_float_rounding_regression(con):
    """pre_close=0.90, high=0.95 → 恰好 5% 上限，不报（防 SQLite ROUND 浮点）。"""
    insert_rows(con, [_st_stale_row(trade_date="2026-07-03", pre_close=0.90,
                                    high=0.95, close=0.95)])
    res = limit.run(con, Context())
    assert _stale_finding(res) is None
    assert res.metrics["band_model_stale_rows"] == 0


def test_band_stale_boundaries_excluded(con):
    """is_st=0 / 创业板 ST / 302 创业板 ST / 停牌 均不参与。"""
    insert_rows(con, [
        stock_row(code="000002.SZ", trade_date="2026-07-06", pre_close=10.0,
                  close=11.2, open_=10.0, high=11.2, low=10.0, is_st=0),
        stock_row(code="300001.SZ", trade_date="2026-07-06", pre_close=10.0,
                  close=11.2, open_=10.0, high=11.2, low=10.0, is_st=1),
        # 302 创业板 ST：20% 板，不参与主板 ST 判定
        stock_row(code="302001.SZ", trade_date="2026-07-06", pre_close=10.0,
                  close=11.2, open_=10.0, high=11.2, low=10.0, is_st=1),
        stock_row(code="000003.SZ", trade_date="2026-07-06", pre_close=10.0,
                  close=11.2, open_=10.0, high=11.2, low=10.0, is_st=1, volume=0),
    ])
    res = limit.run(con, Context())
    assert _stale_finding(res) is None
    assert _stale_finding(res, "band_model_impossible") is None
    assert res.metrics["band_model_stale_candidate_rows"] == 0


def test_band_stale_includes_sh_main_board(con):
    """沪市主板 ST 与深市同断点，按当日板幅判定。

    断点当天（2026-07-06）板幅已是 10%：high 越过 5% 但 ≤10% 不报 stale；
    断点前（2026-07-03）板幅 5%：同样的 high 是真越界 → impossible（ERROR）。
    """
    insert_rows(con, [_st_stale_row(code="600001.SH", trade_date="2026-07-06",
                                    high=10.8, close=10.5)])
    res = limit.run(con, Context())
    assert _stale_finding(res) is None
    assert _stale_finding(res, "band_model_impossible") is None
    assert res.metrics["band_model_stale_rows"] == 0

    insert_rows(con, [_st_stale_row(code="600002.SH", trade_date="2026-07-03",
                                    high=10.8, close=10.5)])
    res = limit.run(con, Context())
    assert _stale_finding(res) is None
    f = _stale_finding(res, "band_model_impossible")
    assert f is not None and f.severity == "ERROR"
    assert any(s.get("code") == "600002.SH" for s in f.samples)


def test_band_stale_after_widen_sz_5_to_10pct_not_reported(con):
    """深市断点后：越过 5% 但 ≤10% → 不报 stale。"""
    insert_rows(con, [_st_stale_row(code="000001.SZ", trade_date="2026-07-06",
                                    high=10.8, close=10.5)])
    res = limit.run(con, Context())
    assert _stale_finding(res) is None
    assert _stale_finding(res, "band_model_impossible") is None
    assert res.metrics["band_model_stale_rows"] == 0


def test_band_impossible_aggregation_and_collapse(con):
    """2 行越界的码只计数不单列；6 行的码单列。"""
    rows = [_st_stale_row(code="000001.SZ", trade_date=f"2026-07-{d:02d}",
                          high=11.5, close=10.5)
            for d in (6, 7, 8, 9, 10, 13)]
    rows += [_st_stale_row(code="000002.SZ", trade_date=f"2026-07-{d:02d}",
                           high=11.5, close=10.5) for d in (6, 7)]
    insert_rows(con, rows)
    res = limit.run(con, Context())
    f = _stale_finding(res, "band_model_impossible")
    assert f is not None
    assert f.impact["rows"] == 8 and f.impact["codes"] == 2
    assert f.impact["collapsed_codes"] == 1
    listed = [s["code"] for s in f.samples if s.get("code") not in (None, "(collapsed)")]
    assert listed == ["000001.SZ"]
    assert f.samples[0]["rows"] == 6
    assert len(f.samples[0]["samples"]) == 3
