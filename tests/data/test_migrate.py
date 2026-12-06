"""迁移核心逻辑单测：代码归一、板别阈值、涨跌停判定、派生 pct、幂等。

只测纯函数与本地临时库，不依赖原库/网络。
"""
from __future__ import annotations

import sqlite3

import pytest

from data.migrate import common as C
from data.migrate import constants as K
from data.migrate import migrate as M
from data.migrate import schema as S


# ---------------------------------------------------------------- code / board

@pytest.mark.parametrize("code,market,expect", [
    ("600000", "sh", "600000.SH"),
    ("000001", "sz", "000001.SZ"),
    ("300750", None, "300750.SZ"),
    ("688001", None, "688001.SH"),
    ("920000", None, "920000.BJ"),
    ("600000.SH", None, "600000.SH"),   # 已是契约格式，幂等
])
def test_to_contract_code(code, market, expect):
    assert C.to_contract_code(code, market) == expect


def test_to_contract_code_unknown_prefix():
    with pytest.raises(ValueError):
        C.to_contract_code("123456")


@pytest.mark.parametrize("code,board", [
    ("600000.SH", "main"), ("000001.SZ", "main"),
    ("300750.SZ", "chinext"), ("301001.SZ", "chinext"),
    ("688001.SH", "star"), ("689009.SH", "star"),
    ("920000.BJ", "bj"),
])
def test_board_of(code, board):
    assert C.board_of(code) == board


@pytest.mark.parametrize("code,is_st,band", [
    ("600000.SH", False, 10.0),
    ("600000.SH", True, 10.0),     # 主板 ST 不传日期按最新规则 10%
    ("300750.SZ", True, 20.0),     # 创业板 ST 仍 20%
    ("688001.SH", False, 20.0),
    ("920000.BJ", False, 30.0),
])
def test_limit_band(code, is_st, band):
    assert C.limit_band_pct(code, is_st) == band


# ---------------------------------------------------------------- limit price / flags

def test_limit_prices_rounding():
    up, dn = C.limit_prices(10.00, 10.0)
    assert up == 11.00 and dn == 9.00
    up, dn = C.limit_prices(2.52, 10.0)
    assert up == 2.77 and dn == 2.27
    # 四舍五入到分：9.995*1.1=10.9945 -> 10.99
    up, _ = C.limit_prices(9.995, 10.0)
    assert up == 10.99


def test_is_limit_up_requires_close_equals_high():
    # 收盘=涨停价且=最高价 -> 涨停
    assert C.is_limit_up(11.0, 11.0, 10.0, 10.0)
    # 盘中摸板又打开（high>close）-> 不算收盘涨停
    assert not C.is_limit_up(10.9, 11.0, 10.0, 10.0)
    # 差一分钱没封住
    assert not C.is_limit_up(10.98, 10.99, 10.0, 10.0)
    # pre_close 缺失 -> False，不抛
    assert not C.is_limit_up(11.0, 11.0, None, 10.0)


def test_is_limit_down():
    assert C.is_limit_down(9.0, 9.0, 10.0, 10.0)
    assert not C.is_limit_down(9.1, 9.0, 10.0, 10.0)


def test_pct_change_null_not_zero():
    assert C.pct_change(11.0, 10.0) == 10.0
    assert C.pct_change(11.0, None) is None
    assert C.pct_change(11.0, 0) is None


def test_classify_source_code():
    assert C.classify_source_code("600000") == "a_share"
    assert C.classify_source_code("113677") == "bond"
    assert C.classify_source_code("123118") == "bond"
    assert C.classify_source_code("200037") == "b_share"
    assert C.classify_source_code("900905") == "b_share"


# ---------------------------------------------------------------- as_of

def test_as_of_rule():
    assert C.cn_as_of("2026-12-04") == "2026-12-04 15:30:00"
    # created_at 不参与 as_of（避免盘中时点引入未来函数）
    assert K.AS_OF_RULE == "trade_date 15:30:00"


# ---------------------------------------------------------------- migration on a fake source

def _make_fake_source(path: str) -> None:
    """构造一个最小原库，覆盖「板别/ST/成交量单位/涨停池覆盖/重复行」等分支。"""
    c = sqlite3.connect(path)
    c.executescript("""
    CREATE TABLE st_stock_universe(code TEXT, symbol TEXT, name TEXT, market TEXT,
                                   board TEXT, is_st INT, first_seen_at TEXT, last_seen_at TEXT);
    CREATE TABLE st_stock_main(code TEXT, symbol TEXT, name TEXT, market TEXT, is_st INT,
                               first_seen_at TEXT, last_seen_at TEXT);
    CREATE TABLE st_stock_daily(id INTEGER PRIMARY KEY, code TEXT, symbol TEXT, trade_date TEXT,
                                open REAL, high REAL, low REAL, close REAL, volume REAL,
                                created_at TEXT, amount REAL);
    CREATE TABLE st_limit_stock(id INTEGER PRIMARY KEY, trade_date TEXT, kind TEXT, code TEXT,
                                name TEXT, streak INT, first_seal_time TEXT,
                                last_seal_time TEXT, created_at TEXT);
    CREATE TABLE st_stock_fund_flow(id INTEGER PRIMARY KEY, code TEXT, trade_date TEXT,
                                    main_net REAL, super_net_em REAL, big_net_em REAL,
                                    created_at TEXT);
    CREATE TABLE st_sector_daily(id INTEGER PRIMARY KEY, node TEXT, trade_date TEXT, name TEXT,
                                 kind TEXT, change_pct REAL, main_net REAL, created_at TEXT);
    CREATE TABLE st_lhb_seat(id INTEGER PRIMARY KEY, trade_date TEXT, code TEXT, side TEXT,
                             rank INT, dept_code TEXT, dept_name TEXT, buy REAL, sell REAL,
                             reason TEXT, created_at TEXT);
    """)
    c.executemany("INSERT INTO st_stock_universe VALUES(?,?,?,?,?,?,?,?)", [
        ("600000", "sh600000", "浦发", "sh", "main", 0, "", ""),
        ("000001", "sz000001", "平安", "sz", "main", 0, "", ""),
        ("688001", "sh688001", "华兴", "sh", "star", 0, "", ""),
        ("600001", "sh600001", "ST示例", "sh", "main", 1, "", ""),
    ])
    # 主板 volume 单位=手；科创板=股
    rows = [
        # 600000：10.00 -> 11.00 涨停（收盘=最高）
        (1, "600000", "sh600000", "2026-12-03", 10.0, 10.1, 9.9, 10.0, 1000,
         "2026-12-03 16:00:00", 1e7),
        (2, "600000", "sh600000", "2026-12-04", 10.1, 11.0, 10.1, 11.0, 1200,
         "2026-12-04 16:00:00", 1.2e7),
        # 000001：首行 pre_close 必须 NULL
        (3, "000001", "sz000001", "2026-12-04", 12.0, 12.1, 11.9, 12.05, 2000,
         "2026-12-04 16:00:00", 2.4e7),
        # 688001：volume 已是股，不乘 100
        (4, "688001", "sh688001", "2026-12-04", 35.0, 35.1, 34.9, 35.0, 5000,
         "2026-12-04 16:00:00", 1.7e5),
        # 600001：ST 涨停 5%，收盘=最高，但涨停池同日标了 up（池优先）
        (5, "600001", "sh600001", "2026-12-04", 10.0, 10.5, 10.0, 10.5, 300,
         "2026-12-04 16:00:00", 3e6),
    ]
    c.executemany("INSERT INTO st_stock_daily VALUES(?,?,?,?,?,?,?,?,?,?,?)", rows)
    # 涨停池：600001 标 up；000001 标 zb（炸板）
    c.executemany("INSERT INTO st_limit_stock VALUES(?,?,?,?,?,?,?,?,?)", [
        (1, "2026-12-04", "zt", "600001", "ST示例", 1, "09:31:00", "09:31:00",
         "2026-12-04 16:00:00"),
        (2, "2026-12-04", "zb", "000001", "平安", None, "10:00:00", None, "2026-12-04 16:00:00"),
    ])
    c.executemany("INSERT INTO st_stock_fund_flow VALUES(?,?,?,?,?,?,?)", [
        (1, "600000", "2026-12-04", 1.5e6, None, None, "2026-12-04 16:00:00"),
    ])
    c.executemany("INSERT INTO st_sector_daily VALUES(?,?,?,?,?,?,?,?)", [
        (1, "ths-hy-881101", "2026-12-04", "种植业", "hy", 1.8, None, "2026-12-04 16:00:00"),
    ])
    # 龙虎榜：含 1 条可转债（应跳过）+ 1 条完全重复（应去重）
    c.executemany("INSERT INTO st_lhb_seat VALUES(?,?,?,?,?,?,?,?,?,?,?)", [
        (1, "2026-12-04", "600000", "buy", 1, "d1", "某营业部", 1e6, 2e5, "r", "t"),
        (2, "2026-12-04", "600000", "buy", 1, "d1", "某营业部", 1e6, 2e5, "r", "t"),
        (3, "2026-12-04", "113677", "buy", 1, "d2", "转债席位", 5e5, 0, "r", "t"),
    ])
    c.commit()
    c.close()


def _run_migrate(src_path, dst_path, *extra):
    rc = M.main(["--source", src_path, "--db", dst_path, *extra])
    assert rc == 0


@pytest.fixture()
def migrated(tmp_path):
    src = str(tmp_path / "src.db")
    dst = str(tmp_path / "dst.db")
    _make_fake_source(src)
    _run_migrate(src, dst)
    return src, dst


def test_migrate_stock_daily_values(migrated):
    _, dst = migrated
    c = sqlite3.connect(dst)
    c.row_factory = sqlite3.Row
    r = c.execute(
        "SELECT * FROM stock_daily WHERE code='600000.SH' AND trade_date='2026-12-04'"
    ).fetchone()
    assert r["pre_close"] == 10.0
    assert r["pct_chg"] == 10.0
    assert r["is_limit_up"] == 1
    assert r["volume"] == 120000          # 手 -> 股
    assert r["turnover"] is None and r["adj_factor"] is None
    assert r["as_of"] == "2026-12-04 15:30:00"

    # 序列首行 pre_close / pct 为 NULL，不补 0
    r0 = c.execute("SELECT pre_close,pct_chg FROM stock_daily WHERE code='000001.SZ'").fetchone()
    assert r0["pre_close"] is None and r0["pct_chg"] is None

    # 科创板不乘 100
    rk = c.execute("SELECT volume FROM stock_daily WHERE code='688001.SH'").fetchone()
    assert rk["volume"] == 5000

    # 涨停池优先：ST 股 5% 封板在池里是 up
    rs = c.execute("SELECT is_limit_up FROM stock_daily WHERE code='600001.SH'").fetchone()
    assert rs["is_limit_up"] == 1
    # 炸板不算涨停
    rz = c.execute("SELECT is_limit_up FROM stock_daily WHERE code='000001.SZ'").fetchone()
    assert rz["is_limit_up"] == 0
    c.close()


def test_migrate_limit_pool_and_lhb(migrated):
    _, dst = migrated
    c = sqlite3.connect(dst)
    c.row_factory = sqlite3.Row
    types = dict(c.execute("SELECT code,limit_type FROM limit_up_pool").fetchall())
    assert types == {"600001.SH": "up", "000001.SZ": "break"}
    n = c.execute("SELECT COUNT(*) FROM lhb_seat").fetchone()[0]
    assert n == 1                      # 重复行去重 + 可转债剔除
    code = c.execute("SELECT code FROM lhb_seat").fetchone()[0]
    assert code == "600000.SH"
    c.close()


def test_migrate_idempotent(migrated):
    src, dst = migrated
    c = sqlite3.connect(dst)
    before = {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in K.TABLES}
    c.close()
    # 二次运行：状态表命中 -> 全跳过
    _run_migrate(src, dst)
    c = sqlite3.connect(dst)
    after = {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in K.TABLES}
    c.close()
    assert before == after
    # 强制重跑（--reset）也不产生重复
    _run_migrate(src, dst, "--reset")
    c = sqlite3.connect(dst)
    again = {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in K.TABLES}
    dup = c.execute(
        "SELECT COUNT(*) FROM (SELECT code,trade_date FROM stock_daily"
        " GROUP BY code,trade_date HAVING COUNT(*)>1)").fetchone()[0]
    c.close()
    assert again == before
    assert dup == 0


def test_migrate_dry_run_writes_nothing(tmp_path):
    src = str(tmp_path / "src.db")
    dst = str(tmp_path / "dst.db")
    _make_fake_source(src)
    _run_migrate(src, dst, "--dry-run")
    import os
    # dry-run 不建目标库（或建了也是空的）
    assert not os.path.exists(dst) or sqlite3.connect(dst).execute(
        "SELECT COUNT(*) FROM stock_daily").fetchone()[0] == 0


def test_schema_does_not_modify_contract(tmp_path):
    """ensure_schema 只读契约，且 5 张行情表齐备。"""
    before = S.CONTRACT_SCHEMA.read_text(encoding="utf-8")
    c = S.connect(tmp_path / "x.db")
    S.ensure_schema(c)
    for t in K.TABLES:
        assert S.has_table(c, t)
    c.close()
    after = S.CONTRACT_SCHEMA.read_text(encoding="utf-8")
    assert before == after
