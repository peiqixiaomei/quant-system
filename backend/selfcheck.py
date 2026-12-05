"""T4 自检：11 档边界 + breadth 合计 + 三接口 200。无需 pytest。

用法：cd backend && python selfcheck.py
"""
from __future__ import annotations

import sys

from fastapi.testclient import TestClient

from app.buckets import BUCKETS, classify, histogram
from app.main import app


def check_buckets() -> None:
    assert len(BUCKETS) == 11, len(BUCKETS)
    # 边界值必须归入右档（左闭右开）
    cases = {
        -10: "-10~-7", -9.99: "-10~-7",
        -7: "-7~-5", -5: "-5~-3", -3: "-3~-1", -1: "-1~1",
        0: "-1~1", 1: "1~3", 3: "3~5", 5: "5~7", 7: "7~10", 10: ">=10",
        -10.01: "<=-10", 9.99: "7~10", -100: "<=-10", 100: ">=10",
    }
    for v, want in cases.items():
        got = classify(v)
        assert got == want, f"{v} -> {got}, want {want}"
    # 覆盖 + 互斥：随机样本合计 = 样本数
    vals = [-50, -10, -9.5, -7, -3, -1, 0, 1, 3, 7, 10, 50]
    h = histogram(vals)
    assert sum(h.values()) == len(vals), h
    print("[ok] buckets: 11 档, 左闭右开, 合计=样本数")


def check_api() -> None:
    with TestClient(app) as c:
        r = c.get("/health")
        assert r.status_code == 200, r.text
        h = r.json()
        assert {"status", "db", "backend", "stock_daily_rows"} <= h.keys(), h
        print("[ok] /health", h)

        r = c.get("/market/daily", params={"code": "600000.SH"})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["count"] == len(d["rows"]) > 0, d
        print("[ok] /market/daily", {"code": d["code"], "count": d["count"]})

        r = c.get("/market/daily", params={"code": "NO_SUCH.SH"})
        assert r.status_code == 404, r.status_code
        print("[ok] /market/daily 无数据 -> 404")

        # 用库里某一天跑 breadth
        date = d["rows"][0]["trade_date"]
        r = c.get("/market/breadth", params={"date": date})
        assert r.status_code == 200, r.text
        b = r.json()
        assert len(b["buckets"]) == 11, b
        assert sum(b["buckets"].values()) == b["sample"], b
        assert b["sum_matches_sample"] is True, b
        print("[ok] /market/breadth", {"date": b["date"], "sample": b["sample"],
                                       "sum": sum(b["buckets"].values()),
                                       "buckets": b["buckets"]})


if __name__ == "__main__":
    check_buckets()
    check_api()
    print("ALL CHECKS PASSED")
    sys.exit(0)
