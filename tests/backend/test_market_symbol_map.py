"""item 74 方案③：后端直读 ``stock_daily`` 的接口也接换代码映射。

``/market/daily``、``/market/breadth``、``latest_closes`` 走 ``backend/app/db.py``，
此前按裸 code 查询：切换日前后的同一只票既双计、又在拼接日造出虚假跳空。
这里在子进程里隔离 db 模块级全局（TARGET/SOURCE）。
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

OLD = "300114.SZ"
NEW = "302132.SZ"
SWITCH = "2025-02-17"
K = 0.986265

_COLUMNS = (
    "code TEXT, trade_date TEXT, open REAL, high REAL, low REAL, close REAL,"
    " pre_close REAL, volume INTEGER, amount REAL, pct_chg REAL, turnover REAL,"
    " adj_factor REAL, is_limit_up INTEGER, is_limit_down INTEGER"
)

# (code, date, price, pre_close, pct_chg, adj_factor)
_ROWS = [
    (OLD, "2025-02-13", 10.0, 10.0, 0.0, 1.0),
    (OLD, "2025-02-14", 10.0, 10.0, 0.0, 1.0),
    # 切换日前 302132 的镜像行：必须被过滤，否则同日双计
    (NEW, "2025-02-14", 20.0, 20.0, 0.0, None),
    # 切换日起 302132 自有行情（pct_chg=-5%）
    (NEW, SWITCH, 9.3695175, 9.86265, -5.0, K),
    ("600000.SH", "2025-02-14", 8.0, 8.0, 0.0, 1.0),
]


def _make_source(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(f"CREATE TABLE stock_daily ({_COLUMNS}, as_of TEXT NOT NULL)")
    for code, date, price, pre_close, pct, adj in _ROWS:
        conn.execute(
            "INSERT INTO stock_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (code, date, price, price, price, price, pre_close,
             1000, 10000.0, pct, 1.0, adj, 0, 0, f"{date} 15:30:00"),
        )
    conn.commit()
    conn.close()


def _run(tmp_path: Path, source: Path, code: str) -> dict:
    target = tmp_path / "target.duckdb"
    env = dict(os.environ)
    env["QUANT_DB"] = str(target)
    env["QUANT_SOURCE_DB"] = str(source)
    env["QUANT_BUSINESS_DB"] = str(tmp_path / "business.db")
    env["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT), str(ROOT / "backend"), env.get("PYTHONPATH", "")]
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT / "backend"),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert out.returncode == 0, f"STDOUT:\n{out.stdout}\nSTDERR:\n{out.stderr}"
    return json.loads(out.stdout.strip().splitlines()[-1])


_BLOCK_NUMPY = """
import sys

class _Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("numpy", "pandas"):
            raise ImportError(f"blocked dependency: {name}")
        return None

sys.meta_path.insert(0, _Block())
"""


def _run_blocked(code: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT), str(ROOT / "backend"), env.get("PYTHONPATH", "")]
    )
    return subprocess.run(
        [sys.executable, "-c", _BLOCK_NUMPY + code],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def test_security_map_imports_without_numpy():
    """读取层底层不能依赖 numpy：backend 只装 requirements.txt 也要能 import。"""
    out = _run_blocked(
        "import data.security_map as sm\n"
        "assert sm.canonical_symbol('300114.SZ') == '302132.SZ'\n"
        "assert sm.remap_rows(['300114.SZ'], ['2025-02-14']) == (['302132.SZ'], [True])\n"
        "assert 'numpy' not in sys.modules\n"
        "print('ok')\n"
    )
    assert out.returncode == 0, f"STDOUT:\n{out.stdout}\nSTDERR:\n{out.stderr}"


def test_backend_db_imports_without_numpy():
    """部署级回归：按 backend/requirements.txt 起服务不能因 numpy 缺失而 ImportError。"""
    out = _run_blocked(
        "import backend.app.db as db\n"
        "assert 'numpy' not in sys.modules\n"
        "print('ok')\n"
    )
    assert out.returncode == 0, f"STDOUT:\n{out.stdout}\nSTDERR:\n{out.stderr}"


def test_daily_page_maps_code_and_filters_mirror(tmp_path):
    source = tmp_path / "src.db"
    _make_source(source)
    code = (
        "import json\n"
        "from app import db\n"
        "db.ensure_init()\n"
        f"rows, total = db.daily_page('{NEW}', None, None)\n"
        f"_, old_total = db.daily_page('{OLD}', None, None)\n"
        "print(json.dumps({'rows': rows, 'total': total,"
        " 'old_total': old_total}))\n"
    )
    out = _run(tmp_path, source, code)
    rows = out["rows"]
    # 302132 一条序列：切换日前来自 300114（重标），切换日起自有；镜像行不出现
    assert [r["trade_date"] for r in rows] == ["2025-02-13", "2025-02-14", SWITCH]
    assert {r["code"] for r in rows} == {NEW}
    assert out["total"] == 3
    # 旧代码查到的行也统一按新代码返回
    assert out["old_total"] == 3
    # 旧段价格按 k 重标；拼接收益 == pct_chg，不是裸比
    assert rows[1]["close"] == pytest.approx(10.0 * K)
    assert rows[2]["close"] == pytest.approx(9.3695175)
    assert rows[2]["pre_close"] == pytest.approx(rows[1]["close"])
    assert rows[2]["close"] / rows[1]["close"] - 1.0 == pytest.approx(-0.05)


def test_pct_chg_values_drops_mirror_row(tmp_path):
    source = tmp_path / "src.db"
    _make_source(source)
    code = (
        "import json\n"
        "from app import db\n"
        "db.ensure_init()\n"
        "print(json.dumps({'n': len(db.pct_chg_values('2025-02-14')),"
        " 'vals': db.pct_chg_values('2025-02-14')}))\n"
    )
    out = _run(tmp_path, source, code)
    # 2025-02-14 原始 3 行（300114 + 302132 镜像 + 600000），镜像行被过滤 -> 2
    assert out["n"] == 2
    assert sorted(out["vals"]) == [0.0, 0.0]


def test_latest_closes_rescales_old_segment(tmp_path):
    source = tmp_path / "src.db"
    _make_source(source)
    code = (
        "import json\n"
        "from app import db\n"
        "db.ensure_init()\n"
        f"print(json.dumps(db.latest_closes(['{NEW}', '600000.SH'], '2025-02-14')))\n"
    )
    out = _run(tmp_path, source, code)
    # 302132 在切换日前取 300114 的收盘价，并按 k 重标到新复权基准
    assert out[NEW] == pytest.approx(10.0 * K)
    assert out["600000.SH"] == pytest.approx(8.0)
