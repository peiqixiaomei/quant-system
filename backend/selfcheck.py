"""自检：11 档边界 + breadth 合计 + 三接口 + /signals（列表/运行）。无需 pytest。

用法：cd backend && python selfcheck.py
真实数据：先设 QUANT_SOURCE_DB 指向 canonical 库再跑。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from app.buckets import BUCKETS, classify, histogram
from app.main import app

DISCLAIMER = "研究参考 · 不可执行 · 未回测"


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
        # T10：DuckDB 路径下四张辅表也应可读
        assert "tables" in h, h
        if h["backend"] == "duckdb":
            for t in ("stock_daily", "limit_up_pool", "fund_flow", "sector_daily", "lhb_seat"):
                assert h["tables"].get(t, -1) >= 0, (t, h["tables"])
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
        assert b["up_count"] + b["down_count"] + b["flat_count"] == b["sample"], b
        print("[ok] /market/breadth", {"date": b["date"], "sample": b["sample"],
                                       "sum": sum(b["buckets"].values()),
                                       "up": b["up_count"], "down": b["down_count"],
                                       "flat": b["flat_count"], "null": b["null_count"],
                                       "buckets": b["buckets"]})


def check_signals() -> None:
    with TestClient(app) as c:
        # ---- GET /signals：读 registry，两条 draft，disclaimer 固定
        r = c.get("/signals")
        assert r.status_code == 200, r.text
        items = r.json()
        assert isinstance(items, list), type(items)
        ids = {s["id"] for s in items}
        assert {"longtou_shouyin", "yiyang_chuansixian"} <= ids, ids
        for s in items:
            assert {"id", "name", "status", "version", "params", "disclaimer"} <= s.keys(), s
            assert s["status"] in ("draft", "backtested", "retired"), s
            assert s["disclaimer"] == DISCLAIMER, s
            assert isinstance(s["params"], dict) and s["params"], s
        print("[ok] /signals", {"count": len(items),
                                "ids": sorted(ids),
                                "statuses": sorted({s["status"] for s in items})})

        # ---- POST /signals/{id}/run
        src = os.environ.get("QUANT_SOURCE_DB") or str(
            Path(__file__).resolve().parents[1] / "data" / "quant.db"
        )
        r = c.post("/signals/longtou_shouyin/run", json={"date": "2026-12-04"})
        if not os.path.exists(src):
            # 无 canonical 库时诚实报 503，不伪造结果
            assert r.status_code == 503, (r.status_code, r.text)
            print("[ok] /signals/{id}/run 无源库 -> 503（设置 QUANT_SOURCE_DB 后测真实数据）")
        else:
            assert r.status_code == 200, r.text
            run = r.json()
            assert run["disclaimer"] == DISCLAIMER, run
            assert run["status"] in ("ok", "no_data", "data_unavailable"), run
            assert {"signal_id", "trade_date", "results", "meta", "count"} <= run.keys(), run
            assert run["count"] == len(run["results"]), run
            if run["status"] == "no_data":
                assert run["meta"].get("reason"), run["meta"]
            for hit in run["results"]:
                assert {"code", "trade_date", "direction", "score", "reason"} <= hit.keys(), hit
                assert hit["direction"] in (-1, 0, 1), hit
            print("[ok] /signals/{id}/run", {
                "status": run["status"], "count": run["count"],
                "scope": run["meta"].get("scope"),
                "reason": run["meta"].get("reason"),
                "sample": run["results"][0] if run["results"] else None,
            })

        # 未知信号 -> 404；非法参数 -> 422；非法日期 -> 422
        assert c.post("/signals/nope/run", json={"date": "2026-12-04"}).status_code == 404
        assert c.post("/signals/longtou_shouyin/run",
                      json={"date": "2026-12-04", "params": {"bogus": 1}}).status_code == 422
        assert c.post("/signals/longtou_shouyin/run",
                      json={"date": "2026/12/04"}).status_code == 422
        print("[ok] /signals/{id}/run 未知信号 404 / 未知参数 422 / 非法日期 422")


def check_uninitialized() -> None:
    """未跑 lifespan（裸 TestClient(app)）直接请求接口不应崩。

    回归缺陷：BACKEND 默认 "sqlite" 但 DB_PATH 是 DuckDB 文件，sqlite3 打开
    会抛 "file is not a database"。用子进程保证 init 状态全新。
    """
    import subprocess

    code = (
        "from fastapi.testclient import TestClient\n"
        "from app.main import app\n"
        "c = TestClient(app)  # 故意不进 with：不触发 lifespan\n"
        "r = c.get('/health')\n"
        "assert r.status_code == 200, r.text\n"
        "b = r.json()\n"
        "assert b['backend'] in ('duckdb', 'sqlite'), b\n"
        "assert b['stock_daily_rows'] > 0, b\n"
        "r = c.get('/market/breadth', params={'date': '2026-12-04'})\n"
        "assert r.status_code in (200, 404), r.text\n"
        "print('backend=%s rows=%s breadth=%s' % "
        "(b['backend'], b['stock_daily_rows'], r.status_code))\n"
    )
    env = dict(os.environ)
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(Path(__file__).resolve().parent),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert out.returncode == 0, (
        f"未 init 直接请求失败:\nSTDOUT:\n{out.stdout}\nSTDERR:\n{out.stderr}"
    )
    print("[ok] 未 init 直接请求接口不崩", out.stdout.strip().splitlines()[-1])


if __name__ == "__main__":
    check_buckets()
    check_api()
    check_signals()
    check_uninitialized()
    print("ALL CHECKS PASSED")
    sys.exit(0)
