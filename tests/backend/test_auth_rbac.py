"""RBAC：viewer 只读、admin 全通、认证关闭时行为不变。"""
from __future__ import annotations

import pytest

from app.auth import auth_enabled, token_roles

ADMIN = "admintoken-123"
VIEWER = "viewertoken-456"


@pytest.fixture()
def auth_env(monkeypatch):
    monkeypatch.setenv("QUANT_AUTH_ADMIN_TOKEN", ADMIN)
    monkeypatch.setenv("QUANT_AUTH_VIEWER_TOKEN", VIEWER)
    monkeypatch.delenv("QUANT_AUTH_TOKENS", raising=False)
    return {"admin": {"Authorization": f"Bearer {ADMIN}"},
            "viewer": {"Authorization": f"Bearer {VIEWER}"}}


@pytest.fixture()
def no_auth(monkeypatch):
    for name in ("QUANT_AUTH_TOKENS", "QUANT_AUTH_ADMIN_TOKEN",
                 "QUANT_AUTH_VIEWER_TOKEN"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture()
def source_db(tmp_path, monkeypatch):
    from tests.jobs.conftest import _make_source

    path = tmp_path / "src.db"
    _make_source(path)
    monkeypatch.setenv("QUANT_SOURCE_DB", str(path))
    monkeypatch.setenv("QUANT_ALERTS_DB", str(tmp_path / "alerts.sqlite"))
    monkeypatch.setenv("QUANT_REPORTS_DB", str(tmp_path / "reports.sqlite"))
    return path


def _write_calls():
    """覆盖所有现有写路由（新增写路由由全局依赖自动覆盖）。"""
    return [
        ("POST", "/signals/yiyang_chuansixian/run", {"date": "2024-01-04"}),
        ("POST", "/backtest/runs", {
            "signal_id": "yiyang_chuansixian", "params": {},
            "data_version": "sha256:test", "metrics": {"sharpe": 0.1}}),
        ("PUT", "/risk/config", {"enabled": False}),
        ("POST", "/batch/run", {"trade_date": "2024-01-04"}),
    ]


def test_viewer_reads_ok_writes_403(client, auth_env):
    for path in ("/health", "/signals", "/risk/config", "/batch/runs"):
        r = client.get(path, headers=auth_env["viewer"])
        assert r.status_code == 200, (path, r.text)
    for method, path, body in _write_calls():
        r = client.request(method, path, json=body, headers=auth_env["viewer"])
        assert r.status_code == 403, (method, path, r.status_code, r.text)
        assert "viewer" not in r.text.lower()


def test_admin_writes_allowed(client, auth_env, source_db):
    for method, path, body in _write_calls():
        r = client.request(method, path, json=body, headers=auth_env["admin"])
        assert r.status_code == 200, (method, path, r.status_code, r.text)


def test_missing_or_bad_token_is_401(client, auth_env):
    assert client.get("/signals").status_code == 401
    assert client.get("/signals", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/signals", headers={"Authorization": "Basic abc"}).status_code == 401


def test_health_is_public_probe_with_auth_enabled(client, auth_env):
    assert client.get("/health").status_code == 200
    assert client.get("/health", headers=auth_env["viewer"]).status_code == 200
    assert client.get("/health", headers={"Authorization": "Bearer nope"}).status_code == 200
    assert client.get("/risk/config").status_code == 401


def test_401_does_not_echo_valid_token(client, auth_env):
    r = client.get("/signals", headers={"Authorization": f"Bearer {ADMIN}x"})
    assert r.status_code == 401
    assert ADMIN not in r.text
    assert VIEWER not in r.text


def test_auth_disabled_everything_allowed(client, no_auth, source_db):
    assert auth_enabled() is False
    for method, path, body in _write_calls():
        r = client.request(method, path, json=body)
        assert r.status_code == 200, (method, path, r.status_code, r.text)
    assert client.get("/signals").status_code == 200


def test_token_roles_parsing(monkeypatch):
    monkeypatch.delenv("QUANT_AUTH_ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("QUANT_AUTH_VIEWER_TOKEN", raising=False)
    monkeypatch.setenv("QUANT_AUTH_TOKENS", "admin:a1,viewer:v1")
    assert token_roles() == {"a1": "admin", "v1": "viewer"}
    monkeypatch.setenv("QUANT_AUTH_TOKENS", '{"admin": "a2", "viewer": "v2"}')
    assert token_roles() == {"a2": "admin", "v2": "viewer"}
    monkeypatch.setenv("QUANT_AUTH_TOKENS", "")
    assert token_roles() == {}
    assert auth_enabled() is False
