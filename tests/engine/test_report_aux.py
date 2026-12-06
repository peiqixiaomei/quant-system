"""T12：report 的 aux 接入、--aux-db 后备、ST 对照档、可复现。"""

from __future__ import annotations

import datetime as dt
import sqlite3

import pytest

from engine import report

SCHEMA = """
CREATE TABLE stock_daily (
  code TEXT NOT NULL, trade_date DATE NOT NULL,
  open REAL, high REAL, low REAL, close REAL, pre_close REAL,
  volume BIGINT, amount REAL, pct_chg REAL, turnover REAL, adj_factor REAL,
  is_limit_up BOOLEAN, is_limit_down BOOLEAN, as_of TIMESTAMP NOT NULL,
  PRIMARY KEY (code, trade_date)
);
CREATE TABLE limit_up_pool (
  code TEXT NOT NULL, trade_date DATE NOT NULL,
  limit_type TEXT, board_count INTEGER, first_time TEXT, last_time TEXT,
  as_of TIMESTAMP NOT NULL, PRIMARY KEY (code, trade_date)
);
"""

AUX_SCHEMA = """
CREATE TABLE stock_meta (
  code TEXT PRIMARY KEY, name TEXT, is_st BOOLEAN, board TEXT,
  as_of TIMESTAMP NOT NULL
);
CREATE TABLE stock_industry (
  code TEXT PRIMARY KEY, sector_code TEXT, sector_name TEXT,
  as_of TIMESTAMP NOT NULL
);
"""

LEGACY_SCHEMA = """
CREATE TABLE st_stock_universe (
  code TEXT PRIMARY KEY, is_st BOOLEAN, as_of TIMESTAMP NOT NULL
);
CREATE TABLE st_sector_member (code TEXT, node TEXT);
CREATE TABLE st_sector_daily (node TEXT, trade_date DATE, kind TEXT);
"""

ST_CODE = "000001.SZ"
CODES = (("600000.SH", 10.0), (ST_CODE, 20.0), ("600519.SH", 30.0))


def _weekdays(n: int) -> list[str]:
    out, d = [], dt.date(2023, 7, 3)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


DATES = _weekdays(330)


def _build(path, *, aux: bool = True, legacy: bool = False) -> str:
    conn = sqlite3.connect(str(path))
    conn.executescript(SCHEMA)
    for i, d in enumerate(DATES):
        for code, base in CODES:
            prev = base + i * 0.01
            cur = base + (i + 1) * 0.01
            conn.execute(
                "INSERT INTO stock_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    code,
                    d,
                    cur,
                    cur + 0.05,
                    cur - 0.05,
                    cur,
                    prev,
                    1_000_000,
                    cur * 1_000_000,
                    None,
                    None,
                    1.0,
                    0,
                    0,
                    f"{d} 15:30:00",
                ),
            )
        if i % 5 == 0:
            for code, _ in CODES:
                conn.execute(
                    "INSERT INTO limit_up_pool VALUES (?,?,?,?,?,?,?)",
                    (code, d, "up", 3, None, None, f"{d} 15:30:00"),
                )
    if aux:
        conn.executescript(AUX_SCHEMA)
        conn.execute(
            "INSERT INTO stock_meta VALUES (?,?,?,?,?)",
            (ST_CODE, "平安银行", 1, "主板", "2026-12-05 18:00:00"),
        )
        conn.execute(
            "INSERT INTO stock_meta VALUES (?,?,?,?,?)",
            ("600000.SH", "浦发银行", 0, "主板", "2026-12-05 18:00:00"),
        )
        for code, _ in CODES:
            conn.execute(
                "INSERT INTO stock_industry VALUES (?,?,?,?)",
                (code, "hy_bank", "银行", "2026-12-05 18:00:00"),
            )
    if legacy:
        conn.executescript(LEGACY_SCHEMA)
        conn.execute(
            "INSERT INTO st_stock_universe VALUES (?,?,?)", ("600519.SH", 1, "2026-12-05 18:00:00")
        )
        conn.execute("INSERT INTO st_sector_member VALUES (?,?)", ("600000.SH", "hy_bank"))
        conn.execute("INSERT INTO st_sector_daily VALUES (?,?,?)", ("hy_bank", DATES[0], "hy"))
    conn.commit()
    conn.close()
    return str(path)


@pytest.fixture()
def main_db(tmp_path):
    return _build(tmp_path / "main.db")


@pytest.fixture()
def legacy_db(tmp_path):
    return _build(tmp_path / "legacy.db", aux=False, legacy=True)


def test_load_aux_reads_same_db(main_db):
    aux, st_as_of = report._load_aux(main_db)
    assert aux.st_source == "stock_meta"
    assert aux.industry_source == "stock_industry"
    assert aux.st_codes == {"000001"}
    assert aux.industry["600000"] == "hy_bank"
    assert st_as_of == "2026-12-05 18:00:00"


def test_load_aux_uses_aux_db_as_fallback(tmp_path):
    plain = _build(tmp_path / "plain.db", aux=False)
    legacy = _build(tmp_path / "legacy2.db", aux=False, legacy=True)
    aux, _ = report._load_aux(plain, legacy)
    assert aux.st_source.startswith("aux:")
    assert aux.st_source.endswith("st_stock_universe")
    assert aux.st_codes == {"600519"}
    assert aux.industry_source.endswith("sector_member/hy")


def test_run_suite_passes_aux_to_signal_source(main_db, monkeypatch):
    captured = []
    orig = report.SignalBacktestSource

    class Recorder(orig):
        def __init__(self, *args, **kwargs):
            captured.append(kwargs.get("aux"))
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(report, "SignalBacktestSource", Recorder)
    payload = report.run_suite(main_db, start=DATES[0], end=DATES[-1])

    assert captured and all(a is not None for a in captured)
    assert all(a.st_source == "stock_meta" for a in captured)
    assert all("000001" in a.st_codes for a in captured)
    assert all(a.industry_source == "stock_industry" for a in captured)

    assert payload["aux"]["st_source"] == "stock_meta"
    assert payload["aux"]["industry_source"] == "stock_industry"
    assert payload["aux"]["degraded"] is False
    assert payload["aux"]["aux_db"] is None


def test_run_suite_records_st_control(main_db):
    payload = report.run_suite(main_db, start=DATES[0], end=DATES[-1])
    assert len(payload["st_control"]) == 2
    for row in payload["st_control"]:
        assert row["params"]["exclude_st"] is False
        assert row["holding_days"] == 5
        assert "exclude_st" not in row["param_label"]


def test_content_hash_reproducible(main_db):
    a = report.run_suite(main_db, start=DATES[0], end=DATES[-1])
    b = report.run_suite(main_db, start=DATES[0], end=DATES[-1])
    assert a["content_hash"] == b["content_hash"]
    assert [r["fingerprint"] for r in a["results"]] == [r["fingerprint"] for r in b["results"]]


def test_render_markdown_states_lookahead_and_sample(main_db):
    payload = report.run_suite(main_db, start=DATES[0], end=DATES[-1])
    md = report.render_markdown(payload)
    assert "ST 快照前视偏差" in md
    # 本夹具 stock_meta 2 行、窗口内 3 只 → 判为全量，样本说明不再写回填警示。
    assert "样本说明：全量数据" in md
    assert "stock_meta" in md and "stock_industry" in md
    assert "degraded" in md
    assert "历史版本（T7" in md


def test_coverage_judge_thresholds():
    """统一判据：覆盖率 >= 0.99 才算全量；池大小未知/为 0 时按未完成处理。"""
    assert report.is_full_coverage(5327, report.FULL_MARKET_CODES) is True
    assert report.is_full_coverage(5300, report.FULL_MARKET_CODES) is True
    assert report.is_full_coverage(5273, report.FULL_MARKET_CODES) is False
    assert report.is_full_coverage(0, report.FULL_MARKET_CODES) is False
    assert report.is_full_coverage(5327, None) is False
    assert report.coverage_ratio(5327, report.FULL_MARKET_CODES) == pytest.approx(1.0)
    # 真实数字：全量 5327/5327；回填期 1400/5327 = 0.26。
    assert report.is_full_coverage(5327, 5327) is True
    assert report.is_full_coverage(1400, 5327) is False
    assert report.coverage_ratio(1400, 5327) == pytest.approx(0.2628, abs=1e-4)


def test_market_pool_codes_reads_stock_meta(main_db, tmp_path):
    """分母来自库内 stock_meta 行数；表缺失或为空时返回 None 供调用方回退。"""
    assert report.market_pool_codes(main_db) == 2  # _build 只插了两行 stock_meta

    no_meta = _build(tmp_path / "no_meta.db", aux=False)
    assert report.market_pool_codes(no_meta) is None

    empty_meta = _build(tmp_path / "empty_meta.db", aux=True)
    conn = sqlite3.connect(empty_meta)
    try:
        conn.execute("DELETE FROM stock_meta")
        conn.commit()
    finally:
        conn.close()
    assert report.market_pool_codes(empty_meta) is None

    assert report.market_pool_codes(str(tmp_path / "missing.db")) is None


def test_market_pool_codes_folds_code_changes(main_db, tmp_path):
    """换代码（300114.SZ -> 302132.SZ）在 stock_meta 里算一只，不是两只。

    分子 ``DataStore.version()["codes"]`` 已按映射去重；分母若仍用 COUNT(*)，
    报告会写出「5326 / 5327 = 99.98%」的假缺口。
    """
    conn = sqlite3.connect(main_db)
    try:
        conn.executemany(
            "INSERT INTO stock_meta (code, as_of) VALUES (?, ?)",
            [("300114.SZ", "2026-12-04"), ("302132.SZ", "2026-12-04")],
        )
        conn.commit()
    finally:
        conn.close()
    # 原有 2 只 + 换代码的两行折叠成 1 只。
    assert report.market_pool_codes(main_db) == 3


def test_run_suite_records_pool_codes_from_db(main_db, tmp_path):
    """payload 的 pool_codes 是库内实测值；没有 stock_meta 时为 None。"""
    payload = report.run_suite(main_db, start=DATES[0], end=DATES[-1])
    assert payload["data_version"]["pool_codes"] == 2

    plain = _build(tmp_path / "plain2.db", aux=False)
    payload2 = report.run_suite(plain, start=DATES[0], end=DATES[-1])
    assert payload2["data_version"]["pool_codes"] is None


def test_sample_note_warns_when_pool_partial(tmp_path):
    """部分覆盖：stock_meta 缺失时回退 5327，3 只代码必须保留警示并注明回退。"""
    plain = _build(tmp_path / "partial.db", aux=False)
    payload = report.run_suite(plain, start=DATES[0], end=DATES[-1])
    assert payload["data_version"]["pool_codes"] is None
    assert report.is_full_coverage(payload["data_version"]["codes"],
                                   report.FULL_MARKET_CODES) is False
    md = report.render_markdown(payload)
    assert "样本说明：股票池仍在回填" in md
    assert "仍在回填" in md
    assert "必须按同一口径重跑" in md
    assert "样本说明：全量数据" not in md
    assert "全市场分母为回退值" in md


def test_sample_note_reports_full_coverage(main_db):
    """全量覆盖：分母用 payload 的 pool_codes（库内实测），标题改「全量数据」。"""
    payload = report.run_suite(main_db, start=DATES[0], end=DATES[-1])
    dv = payload["data_version"]
    payload["data_version"] = {
        **dv,
        "codes": 5327,
        "pool_codes": 5327,
        "rows": 7_253_554,
    }
    md = report.render_markdown(payload)
    assert "样本说明：全量数据" in md
    assert "全市场 5327 只" in md
    assert f"`{dv['first_date']} ~ {dv['last_date']}`" in md
    assert "仍在回填" not in md
    assert "远小于全市场" not in md
    assert "必须按同一口径重跑" not in md
    assert "（仍在回填）" not in md
    assert "全市场分母为回退值" not in md


def test_sample_note_uses_pool_from_db_not_constant(main_db):
    """库内池大小与历史常量不同时，正文必须用库内值（5327 只是回退兜底）。"""
    payload = report.run_suite(main_db, start=DATES[0], end=DATES[-1])
    dv = payload["data_version"]
    payload["data_version"] = {**dv, "codes": 6000, "pool_codes": 6000}
    md = report.render_markdown(payload)
    assert "样本说明：全量数据" in md
    assert "全市场 6000 只" in md
    assert "全市场 5327 只" not in md
