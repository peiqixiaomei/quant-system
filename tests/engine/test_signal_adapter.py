"""signals → engine 适配层：与 MarketView 语义一致、防未来函数、字段对齐。"""
import sqlite3

import pytest

from engine.data import DataStore, FutureDataError
from engine.signal_adapter import LimitUpPool, SignalBacktestSource, StoreView
from engine.signals import SignalRow
from signals.base import AsOfViolation
from signals.registry import get as get_signal
from signals.view import open_view
from tests.engine.conftest import make_bar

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

DATES = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07",
         "2025-01-08", "2025-01-09", "2025-01-10"]


def _build_db(path):
    conn = sqlite3.connect(str(path))
    conn.executescript(SCHEMA)
    for i, d in enumerate(DATES):
        for code, base in (("600000.SH", 10.0), ("000001.SZ", 20.0)):
            price = base + i * 0.1
            conn.execute(
                "INSERT INTO stock_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (code, d, price, price + 0.05, price - 0.05, price, price - 0.1,
                 1_000_000, price * 1_000_000, 1.0, None, None, 0, 0,
                 f"{d} 15:30:00"),
            )
    conn.execute("INSERT INTO limit_up_pool VALUES (?,?,?,?,?,?,?)",
                 ("600000.SH", DATES[0], "up", 3, None, None,
                  f"{DATES[0]} 15:30:00"))
    conn.execute("INSERT INTO limit_up_pool VALUES (?,?,?,?,?,?,?)",
                 ("000001.SZ", DATES[1], "up", 2, None, None,
                  f"{DATES[1]} 15:30:00"))
    conn.commit()
    conn.close()


@pytest.fixture()
def store(tmp_path):
    p = tmp_path / "quant.db"
    _build_db(p)
    return DataStore.from_db(p), p


def test_store_view_matches_market_view(store):
    s, p = store
    view = StoreView(s, DATES[-1], LimitUpPool.from_db(p))
    ref = open_view(p, DATES[-1])
    for code in ("600000.SH", "000001.SZ"):
        assert [b.trade_date for b in view.bars(code)] == \
               [b.trade_date for b in ref.bars(code)]
        assert [b.close for b in view.bars(code)] == \
               [b.close for b in ref.bars(code)]
        assert [b.close for b in view.bars(code, limit=2)] == \
               [b.close for b in ref.bars(code, limit=2)]
    assert view.calendar() == ref.calendar()
    assert [b.code for b in view.bars_on(DATES[0])] == \
           [b.code for b in ref.bars_on(DATES[0])]
    assert view.bar_counts() == ref.bar_counts()
    win = view.bars_window(DATES[1], DATES[-1])
    ref_win = ref.bars_window(DATES[1], DATES[-1])
    assert set(win) == set(ref_win)
    for code in win:
        assert [b.trade_date for b in win[code]] == \
               [b.trade_date for b in ref_win[code]]
    assert view.limit_up_rows(DATES[0], DATES[-1]) == \
           ref.limit_up_rows(DATES[0], DATES[-1])
    assert view.max_board_on(DATES[0]) == ref.max_board_on(DATES[0])
    assert view.limit_up_dates(DATES[0], DATES[-1]) == \
           ref.limit_up_dates(DATES[0], DATES[-1])


def test_store_view_rejects_future_reads(store):
    s, p = store
    view = StoreView(s, DATES[1], LimitUpPool.from_db(p))
    with pytest.raises(FutureDataError):
        view.bars("600000.SH", end=DATES[2])
    with pytest.raises(FutureDataError):
        view.bars_on(DATES[2])
    with pytest.raises(FutureDataError):
        view.bars_window(DATES[0], DATES[2])
    with pytest.raises(FutureDataError):
        view.limit_up_rows(DATES[0], DATES[2])
    with pytest.raises(FutureDataError):
        view.bar_counts(DATES[2])


def test_pool_rejects_as_of_after_trade_date(tmp_path):
    p = tmp_path / "bad.db"
    conn = sqlite3.connect(str(p))
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO limit_up_pool VALUES (?,?,?,?,?,?,?)",
                 ("600000.SH", "2025-01-02", "up", 3, None, None,
                  "2025-01-03 15:30:00"))
    conn.commit()
    conn.close()
    with pytest.raises(FutureDataError):
        LimitUpPool.from_db(p)


def test_signal_source_rows_use_decision_date(store):
    """信号行的 trade_date 必须是决策日（T 日），不是信号内部的首阴日。"""
    s, p = store
    src = SignalBacktestSource("longtou_shouyin", s, LimitUpPool.from_db(p),
                               {"min_streak": 2, "lookback": 3, "max_wait": 1})
    rows = src.generate(s.access(DATES[1]), DATES[1])
    assert all(isinstance(r, SignalRow) for r in rows)
    assert all(r.trade_date == DATES[1] for r in rows)
    assert all(r.direction == 1 for r in rows)


def test_signal_source_rejects_generate_after_as_of(store):
    s, p = store
    src = SignalBacktestSource("longtou_shouyin", s, LimitUpPool.from_db(p))
    with pytest.raises(FutureDataError):
        src.generate(s.access(DATES[0]), DATES[1])


def test_adapter_output_matches_direct_signal_run(store):
    s, p = store
    pool = LimitUpPool.from_db(p)
    for sig_id, params in (("longtou_shouyin", {"min_streak": 2, "lookback": 3}),
                           ("yiyang_chuansixian", {"min_listed_days": 0})):
        src = SignalBacktestSource(sig_id, s, pool, params)
        for d in DATES[2:]:
            got = [(r.code, r.direction, r.score) for r in src.generate(s.access(d), d)]
            run = get_signal(sig_id).run(open_view(p, d), d, params)
            want = [(r.code, r.direction, float(r.score or 0.0))
                    for r in run.results if r.direction == 1]
            assert got == want, (sig_id, d)


def test_signal_as_of_violation_propagates(store):
    """signals 侧的 guard 仍然生效：视图越过 as_of 时抛 AsOfViolation。"""
    s, p = store
    view = StoreView(s, DATES[1], LimitUpPool.from_db(p))
    with pytest.raises(AsOfViolation):
        # 直接喂给信号一个未来 as_of 的视图，信号内部 guard_as_of 必须拒绝
        sig = get_signal("yiyang_chuansixian")
        sig.run(view, DATES[2], {"min_listed_days": 0})


def test_store_view_is_st_uses_history_by_date(tmp_path):
    """StoreView.is_st 按 view 决策日查历史 ST，而不是快照集合。"""
    from signals.auxdata import Aux

    p = tmp_path / "q.db"
    _build_db(p)
    conn = sqlite3.connect(str(p))
    conn.execute("ALTER TABLE stock_daily ADD COLUMN is_st BOOLEAN")
    conn.execute("UPDATE stock_daily SET is_st=0")
    conn.execute("UPDATE stock_daily SET is_st=1 WHERE code='600000.SH' AND trade_date=?",
                 (DATES[2],))
    conn.commit()
    conn.close()

    s = DataStore.from_db(p)
    pool = LimitUpPool.from_db(p)
    aux = Aux(st_codes={"600000"}, st_source="stock_meta",
              st_snapshot_source="stock_meta")
    from signals.auxdata import load_aux
    conn = sqlite3.connect(str(p))
    aux = load_aux(conn)
    conn.close()

    view = StoreView(s, DATES[-1], pool, aux)
    assert view.is_st("600000.SH", DATES[2]) is True
    assert view.is_st("600000.SH", DATES[1]) is False
    # 未给 date 时用 as_of
    assert view.is_st("600000.SH") is False
    assert aux.st_source == "stock_daily.is_st"
