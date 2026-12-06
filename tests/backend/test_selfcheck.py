"""backend/selfcheck.py：把手工自检脚本纳入 pytest。

- ``check_buckets`` 用真实 buckets 模块，验证 11 档边界断言本身。
- ``check_api`` / ``check_signals`` / ``check_uninitialized`` 依赖真实库与真实
  进程，这里用契约化的假 client / 假 subprocess 验证自检脚本的判定逻辑：
  合法响应必须通过，契约被破坏必须 assert 失败。
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

DISCLAIMER = "研究参考 · 不可执行 · 未回测"


def _load_selfcheck():
    import selfcheck

    return selfcheck


def test_check_buckets_passes(capsys):
    sc = _load_selfcheck()
    sc.check_buckets()
    assert "[ok] buckets" in capsys.readouterr().out


class _Resp:
    def __init__(self, status_code: int, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body

    @property
    def text(self):
        return json.dumps(self._body)


class _FakeClient:
    """按 (method, path) 查表返回预置响应。"""

    def __init__(self, responses: dict) -> None:
        self._responses = responses
        self.calls: list[tuple[str, str]] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def _get(self, method: str, path: str, **kw):
        self.calls.append((method, path))
        return self._responses[(method, path)]

    def get(self, path: str, **kw):
        return self._get("GET", path, **kw)

    def post(self, path: str, **kw):
        return self._get("POST", path, **kw)


def _health(backend="sqlite"):
    tables = {t: 1 for t in ("stock_daily", "limit_up_pool", "fund_flow",
                             "sector_daily", "lhb_seat")}
    return {"status": "ok", "db": "x", "backend": backend,
            "stock_daily_rows": 8, "tables": tables}


def _breadth(date="2026-12-04"):
    buckets = {
        "<=-10": 0, "-10~-7": 0, "-7~-5": 0, "-5~-3": 0, "-3~-1": 0,
        "-1~1": 1, "1~3": 1, "3~5": 0, "5~7": 0, "7~10": 0, ">=10": 0,
    }
    return {"date": date, "sample": 2, "buckets": buckets,
            "sum_matches_sample": True, "up_count": 1, "down_count": 0,
            "flat_count": 1, "null_count": 0}


def _api_responses(backend="sqlite", breadth=None):
    return {
        ("GET", "/health"): _Resp(200, _health(backend)),
        ("GET", "/market/daily"): _Resp(
            200, {"code": "600000.SH", "count": 1,
                  "rows": [{"trade_date": "2026-12-04"}]}
        ),
        ("GET", "/market/breadth"): _Resp(200, breadth or _breadth()),
    }


def test_check_api_accepts_valid_payload(monkeypatch, capsys):
    sc = _load_selfcheck()
    fake = _FakeClient(_api_responses())
    # 404 分支单独返回
    fake._responses[("GET", "/market/daily")] = _Resp(
        200, {"code": "600000.SH", "count": 1, "rows": [{"trade_date": "2026-12-04"}]}
    )
    monkeypatch.setattr(sc, "TestClient", lambda app: fake)
    # 第一次 /market/daily 成功、第二次 404：用计数型 client
    class _SeqClient(_FakeClient):
        def __init__(self):
            super().__init__(_api_responses())
            self._daily_calls = 0

        def get(self, path, **kw):
            if path == "/market/daily":
                self._daily_calls += 1
                if self._daily_calls == 2:
                    self.calls.append(("GET", path))
                    return _Resp(404, {"detail": "no data"})
            return super().get(path, **kw)

    seq = _SeqClient()
    monkeypatch.setattr(sc, "TestClient", lambda app: seq)
    sc.check_api()
    assert "[ok] /market/breadth" in capsys.readouterr().out
    assert ("GET", "/market/breadth") in seq.calls


def test_check_api_rejects_bucket_sum_mismatch(monkeypatch):
    sc = _load_selfcheck()
    bad = _breadth()
    bad["buckets"]["-1~1"] = 9  # 合计 != sample
    fake = _FakeClient(_api_responses(breadth=bad))
    monkeypatch.setattr(sc, "TestClient", lambda app: fake)
    with pytest.raises(AssertionError):
        sc.check_api()


def test_check_api_duckdb_requires_aux_tables(monkeypatch):
    sc = _load_selfcheck()
    health = _health("duckdb")
    health["tables"]["lhb_seat"] = -1  # 缺表
    fake = _FakeClient(_api_responses(backend="duckdb"))
    fake._responses[("GET", "/health")] = _Resp(200, health)
    monkeypatch.setattr(sc, "TestClient", lambda app: fake)
    with pytest.raises(AssertionError):
        sc.check_api()


def _signals_list():
    return [
        {"id": "longtou_shouyin", "name": "龙头首阴", "status": "draft",
         "version": "0.1.0", "params": {"lookback": {"default": 10}},
         "disclaimer": DISCLAIMER},
        {"id": "yiyang_chuansixian", "name": "一阳穿四线", "status": "draft",
         "version": "0.1.0", "params": {"n": {"default": 5}},
         "disclaimer": DISCLAIMER},
    ]


def _signal_run():
    return {
        "signal_id": "longtou_shouyin", "trade_date": "2026-12-04",
        "status": "ok", "disclaimer": DISCLAIMER, "count": 1,
        "results": [{"code": "600001.SH", "trade_date": "2026-12-04",
                     "direction": 1, "score": 0.8, "reason": "首阴"}],
        "meta": {"scope": "sector"},
    }


def _signals_client():
    return _FakeClient(
        {
            ("GET", "/signals"): _Resp(200, _signals_list()),
            ("POST", "/signals/longtou_shouyin/run"): _Resp(200, _signal_run()),
            ("POST", "/signals/nope/run"): _Resp(404, {"detail": "unknown"}),
        }
    )


def test_check_signals_with_source_db(monkeypatch, capsys, tmp_path):
    sc = _load_selfcheck()
    src = tmp_path / "quant.db"
    src.write_bytes(b"")
    monkeypatch.setenv("QUANT_SOURCE_DB", str(src))
    fake = _signals_client()

    class _Seq(_FakeClient):
        def __init__(self):
            super().__init__(fake._responses)
            self._runs = 0

        def post(self, path, **kw):
            if path == "/signals/longtou_shouyin/run":
                self._runs += 1
                if self._runs == 2:  # 未知参数
                    self.calls.append(("POST", path))
                    return _Resp(422, {"detail": "bad param"})
                if self._runs == 3:  # 非法日期
                    self.calls.append(("POST", path))
                    return _Resp(422, {"detail": "bad date"})
            return super().post(path, **kw)

    seq = _Seq()
    monkeypatch.setattr(sc, "TestClient", lambda app: seq)
    sc.check_signals()
    out = capsys.readouterr().out
    assert "[ok] /signals" in out
    assert "[ok] /signals/{id}/run" in out


def test_check_signals_without_source_db_returns_503(monkeypatch, capsys, tmp_path):
    sc = _load_selfcheck()
    monkeypatch.setenv("QUANT_SOURCE_DB", str(tmp_path / "missing.db"))
    fake = _signals_client()
    fake._responses[("POST", "/signals/longtou_shouyin/run")] = _Resp(
        503, {"detail": "no source"}
    )

    class _Seq(_FakeClient):
        def __init__(self):
            super().__init__(fake._responses)
            self._runs = 0

        def post(self, path, **kw):
            if path == "/signals/longtou_shouyin/run":
                self._runs += 1
                if self._runs > 1:
                    self.calls.append(("POST", path))
                    return _Resp(422, {"detail": "bad"})
            return super().post(path, **kw)

    monkeypatch.setattr(sc, "TestClient", lambda app: _Seq())
    sc.check_signals()
    assert "无源库 -> 503" in capsys.readouterr().out


def test_check_signals_no_data_requires_reason(monkeypatch, capsys, tmp_path):
    sc = _load_selfcheck()
    src = tmp_path / "quant.db"
    src.write_bytes(b"")
    monkeypatch.setenv("QUANT_SOURCE_DB", str(src))
    no_data = dict(_signal_run(), status="no_data", count=0, results=[],
                   meta={"reason": "涨停池为空"})
    fake = _signals_client()
    fake._responses[("POST", "/signals/longtou_shouyin/run")] = _Resp(200, no_data)

    class _Seq(_FakeClient):
        def __init__(self):
            super().__init__(fake._responses)
            self._runs = 0

        def post(self, path, **kw):
            if path == "/signals/longtou_shouyin/run":
                self._runs += 1
                if self._runs > 1:
                    self.calls.append(("POST", path))
                    return _Resp(422, {"detail": "bad"})
            return super().post(path, **kw)

    monkeypatch.setattr(sc, "TestClient", lambda app: _Seq())
    sc.check_signals()
    assert "[ok] /signals/{id}/run" in capsys.readouterr().out


def test_check_signals_no_data_without_reason_fails(monkeypatch, tmp_path):
    sc = _load_selfcheck()
    src = tmp_path / "quant.db"
    src.write_bytes(b"")
    monkeypatch.setenv("QUANT_SOURCE_DB", str(src))
    bad = dict(_signal_run(), status="no_data", count=0, results=[], meta={})
    fake = _signals_client()
    fake._responses[("POST", "/signals/longtou_shouyin/run")] = _Resp(200, bad)

    class _Seq(_FakeClient):
        def __init__(self):
            super().__init__(fake._responses)
            self._runs = 0

        def post(self, path, **kw):
            if path == "/signals/longtou_shouyin/run":
                self._runs += 1
                if self._runs > 1:
                    self.calls.append(("POST", path))
                    return _Resp(422, {"detail": "bad"})
            return super().post(path, **kw)

    monkeypatch.setattr(sc, "TestClient", lambda app: _Seq())
    with pytest.raises(AssertionError):
        sc.check_signals()


def test_check_uninitialized_runs_subprocess(monkeypatch, capsys):
    sc = _load_selfcheck()
    seen: dict = {}

    def _run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["cwd"] = kwargs["cwd"]
        return SimpleNamespace(
            returncode=0, stdout="backend=sqlite rows=8 breadth=200\n", stderr=""
        )

    # check_uninitialized 内部 import subprocess，直接 patch 标准库模块。
    monkeypatch.setattr("subprocess.run", _run)
    sc.check_uninitialized()
    assert seen["cmd"][1] == "-c"
    assert "from app.main import app" in seen["cmd"][2]
    assert seen["cwd"] == str(Path(sc.__file__).resolve().parent)
    assert "[ok] 未 init 直接请求接口不崩" in capsys.readouterr().out


def test_check_uninitialized_surfaces_failure(monkeypatch):
    sc = _load_selfcheck()
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, **kw: SimpleNamespace(returncode=1, stdout="", stderr="boom"),
    )
    with pytest.raises(AssertionError) as exc:
        sc.check_uninitialized()
    assert "boom" in str(exc.value)
