"""tests/backend 夹具：临时业务库 + TestClient。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "backend"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))


@pytest.fixture()
def business_db(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "business.db"
    monkeypatch.setenv("QUANT_BUSINESS_DB", str(path))
    return path


@pytest.fixture()
def client(business_db):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c
