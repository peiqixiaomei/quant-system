"""item 74 方案③：``signals/auxdata`` 的历史 ST 按 canonical code 记录。

切换日前 ST 记在 ``300114.SZ`` 下，映射后按 ``302132.SZ`` 也必须查得到。
"""
from __future__ import annotations

import sqlite3

from signals.auxdata import load_aux

OLD = "300114.SZ"
NEW = "302132.SZ"
DATES = ["2025-02-13", "2025-02-14", "2025-02-17"]


def _build(b) -> None:
    for d in DATES:
        b.bar(OLD, d, 10.0, 10.0, pre_close=10.0, pct_chg=0.0, is_st=1)
        # 切换日前的镜像行：ST 状态是 0，不应覆盖旧代码的标记
        b.bar(NEW, d, 20.0, 20.0, pre_close=20.0, pct_chg=0.0, is_st=0)
        b.bar("600000.SH", d, 8.0, 8.0, pre_close=8.0, pct_chg=0.0, is_st=0)


def test_history_st_is_recorded_under_canonical_code(make_db):
    path = make_db(_build)
    conn = sqlite3.connect(path)
    try:
        aux = load_aux(conn)
    finally:
        conn.close()

    assert set(DATES) <= aux.st_covered_dates
    for d in DATES:
        assert aux.is_st(NEW, d) is True
        assert aux.is_st("600000.SH", d) is False
