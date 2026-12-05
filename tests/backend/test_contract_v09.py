"""契约 v0.9 守卫：batch 路由、BatchRun schema、RBAC securitySchemes。"""
from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = yaml.safe_load((ROOT / "contracts" / "openapi.yaml").read_text(encoding="utf-8"))


def test_version_and_changelog_keep_history() -> None:
    assert SPEC["info"]["version"] == "0.9.0"
    changelog = (ROOT / "contracts" / "CHANGELOG.md").read_text(encoding="utf-8")
    assert changelog.count("## v0.9") == 1
    for version in ("v0.9", "v0.8", "v0.7", "v0.6", "v0.5", "v0.4", "v0.3", "v0.2", "v0.1"):
        assert f"## {version}" in changelog, version
    assert "0.8.0 已由 #17 发布" in changelog


def test_batch_paths_and_schemas() -> None:
    assert "/batch/runs" in SPEC["paths"] and "/batch/run" in SPEC["paths"]
    post = SPEC["paths"]["/batch/run"]["post"]
    assert post["security"] == [{"bearerAuth": []}]
    assert "401" in post["responses"] and "403" in post["responses"]
    schemas = SPEC["components"]["schemas"]
    for name in ("BatchRun", "BatchRunList", "BatchRunRequest",
                 "BatchRunResult", "BatchStepOutcome"):
        assert name in schemas, name
    required = set(schemas["BatchRun"]["required"])
    assert {"run_id", "kind", "trade_date", "status", "started_at", "finished_at",
            "error", "attempt"} <= required
    props = schemas["BatchRun"]["properties"]
    assert props["kind"]["enum"] == ["signal", "alert", "report"]
    assert props["status"]["enum"] == ["running", "success", "failed", "skipped"]


def test_security_scheme_and_default_off_documented() -> None:
    scheme = SPEC["components"]["securitySchemes"]["bearerAuth"]
    assert scheme["type"] == "http" and scheme["scheme"] == "bearer"
    assert "认证关闭" in scheme["description"]
    assert SPEC["security"] == [{"bearerAuth": []}]
    assert "认证默认关闭" in SPEC["info"]["description"]


def test_batch_run_schema_matches_store() -> None:
    from backend.jobs.store import KINDS, STATUSES

    props = SPEC["components"]["schemas"]["BatchRun"]["properties"]
    assert list(KINDS) == props["kind"]["enum"]
    assert set(STATUSES) == set(props["status"]["enum"])


def test_db_schema_and_dictionary_have_batch_run() -> None:
    ddl = (ROOT / "contracts" / "db-schema.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS batch_run" in ddl
    for column in ("run_id", "kind", "trade_date", "status", "started_at",
                   "finished_at", "error", "attempt", "forced", "skip_count"):
        assert column in ddl
    assert "UNIQUE (trade_date, kind)" in ddl
    dictionary = (ROOT / "contracts" / "data-dictionary.md").read_text(encoding="utf-8")
    assert "### batch_run" in dictionary
    assert "v0.9" in dictionary
