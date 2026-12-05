"""契约与实现的一致性守卫。

v0.3 的教训：`openapi.yaml` 的 `Signal` schema 只有 4 个字段，而 `GET /signals`
实际返回 6 个，契约落后于实现两个月没人发现。本文件把「契约说的」和「代码做的」
钉在一起，任一侧漂移都会红。

只做静态对照，不连库、不启服务。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
OPENAPI = ROOT / "contracts" / "openapi.yaml"
EVENTS = ROOT / "contracts" / "events.md"


@pytest.fixture(scope="module")
def spec() -> dict:
    return yaml.safe_load(OPENAPI.read_text(encoding="utf-8"))


def _walk_refs(node, out: set[str]) -> set[str]:
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "$ref" and isinstance(v, str):
                out.add(v)
            else:
                _walk_refs(v, out)
    elif isinstance(node, list):
        for v in node:
            _walk_refs(v, out)
    return out


def test_every_ref_resolves(spec: dict) -> None:
    """每个 $ref 都指向 components.schemas 里真实存在的 schema。"""
    names = set(spec["components"]["schemas"])
    refs = _walk_refs(spec, set())
    missing = sorted({r for r in refs if r.split("/")[-1] not in names})
    assert not missing, f"未解析的 $ref: {missing}"


def test_every_path_has_response_schema(spec: dict) -> None:
    """不再有「只有 description 没有 schema」的占位响应——v0.3 就是栽在这。"""
    naked = []
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            if method not in {"get", "post", "put", "delete", "patch"}:
                continue
            for code, resp in op["responses"].items():
                content = resp.get("content") or {}
                has_schema = any(
                    "schema" in media for media in content.values()
                )
                if not has_schema and code.startswith("2"):
                    naked.append(f"{method.upper()} {path} {code}")
    assert not naked, f"2xx 响应缺少 schema: {naked}"


def test_signal_schema_matches_backend_list_fields(spec: dict) -> None:
    """`Signal` 的字段集 == 后端 `_LIST_FIELDS`，一个不多一个不少。"""
    from app.signals_api import _LIST_FIELDS

    props = set(spec["components"]["schemas"]["Signal"]["properties"])
    assert props == set(_LIST_FIELDS), (
        f"契约多声明: {sorted(props - set(_LIST_FIELDS))}；"
        f"契约漏声明: {sorted(set(_LIST_FIELDS) - props)}"
    )


def test_signal_schema_does_not_promise_undeclared_fields(spec: dict) -> None:
    """列表接口不返回的声明字段，契约里不能出现（否则前端会按契约取值拿 undefined）。"""
    from app.signals_api import _LIST_FIELDS
    from signals.registry import describe_all

    declared = set(describe_all()[0])
    props = set(spec["components"]["schemas"]["Signal"]["properties"])
    never_returned = declared - set(_LIST_FIELDS)
    assert not (props & never_returned), (
        f"契约声明了列表接口不返回的字段: {sorted(props & never_returned)}"
    )


def test_alert_severity_enum_matches_rule_engine(spec: dict) -> None:
    """`Alert.severity` 取值域 == `alerts.base.SEVERITIES`。"""
    from alerts.base import SEVERITIES

    enum = spec["components"]["schemas"]["Alert"]["properties"]["severity"]["enum"]
    assert enum == list(SEVERITIES), f"契约 {enum} != 引擎 {list(SEVERITIES)}"


def test_events_md_severity_matches_rule_engine() -> None:
    """events.md 的 severity **字段定义**必须与引擎一致。

    只认「- `severity`：...」这一定义行，不认变更记录里引用的旧取值域——
    v0.1 曾写成 info|warning|critical，那条历史记录要留着说明改过什么。
    """
    from alerts.base import SEVERITIES

    text = EVENTS.read_text(encoding="utf-8")
    defs = re.findall(r"^- `severity`：(.+)$", text, flags=re.MULTILINE)
    assert len(defs) == 1, f"events.md 应恰有一处 severity 字段定义，实际 {len(defs)} 处"
    # 取值域可写成 `a|b|c` 或 `a` / `b` / `c` 两种；取定义行里所有反引号内容。
    found = re.findall(r"`([a-z][a-z|]*)`", defs[0])
    assert found, f"severity 定义行未给出取值域: {defs[0]}"
    values = found[0].split("|") if "|" in found[0] else found
    assert values == list(SEVERITIES), (
        f"events.md 声明 {values}，引擎是 {list(SEVERITIES)}"
    )


def test_breadth_declares_count_fields(spec: dict) -> None:
    """breadth 的真实涨跌家数字段必须在契约里，否则前端又会自己算一遍。"""
    props = set(spec["components"]["schemas"]["Breadth"]["properties"])
    for field in ("up_count", "down_count", "flat_count", "null_count", "sample", "buckets"):
        assert field in props, f"Breadth 缺字段 {field}"


def test_paper_order_documents_dual_semantics(spec: dict) -> None:
    """`PaperOrder` 必须写明 pending/filled 两种语义，否则读者会以为 price 恒为委托价。"""
    desc = spec["components"]["schemas"]["PaperOrder"]["description"]
    assert "pending" in desc and "filled" in desc
