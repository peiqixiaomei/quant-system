"""全局 RBAC：简单 bearer token（admin / viewer），不接外部 IdP。

配置（全部可选，**默认不配置即关闭认证**）：

- ``QUANT_AUTH_TOKENS``：逗号分隔的 ``role:token``，role 取 ``admin`` / ``viewer``；
  也接受 JSON 对象 ``{"admin": "<token>", "viewer": "<token>"}``。
- ``QUANT_AUTH_ADMIN_TOKEN`` / ``QUANT_AUTH_VIEWER_TOKEN``：两个独立变量，便于
  只注入一个角色；与 ``QUANT_AUTH_TOKENS`` 合并，同名 token 以 admin 优先。

判定规则（按 HTTP 方法，覆盖现有与将来的所有写路由）：

- ``GET`` / ``HEAD`` / ``OPTIONS`` 是读：admin / viewer 都可；
- 其余方法一律视为写：只有 admin 可；viewer 返回 **403**；
- 未带 token 或 token 无效返回 **401**，错误体不包含任何 token 片段。

``/health`` 是未认证探针：部署链路里的 watchdog / status / start 都直接调它且
不带 token，因此无论认证是否开启都放行；其余路径一律按上面的规则判定。

认证关闭时依赖直接放行，行为与引入 RBAC 前完全一致。
token 只在请求头里比较，不写日志、不回显。
"""
from __future__ import annotations

import hmac
import json
import os
from typing import Mapping

from fastapi import HTTPException, Request

READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
ROLES = ("admin", "viewer")
PUBLIC_PATHS = frozenset({"/health"})


def _parse_tokens(raw: str) -> dict[str, str]:
    """解析 ``role:token`` 逗号列表或 JSON 对象；非法条目忽略。"""
    raw = (raw or "").strip()
    if not raw:
        return {}
    out: dict[str, str] = {}
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
        except ValueError:
            return {}
        if isinstance(data, dict):
            for role, token in data.items():
                if role in ROLES and isinstance(token, str) and token:
                    out[token] = role
        return out
    for item in raw.split(","):
        item = item.strip()
        if not item or ":" not in item:
            continue
        role, token = item.split(":", 1)
        role, token = role.strip(), token.strip()
        if role in ROLES and token:
            out[token] = role
    return out


def token_roles(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """当前生效的 token -> role 映射；空字典表示认证关闭。"""
    env = environ if environ is not None else os.environ
    tokens = _parse_tokens(env.get("QUANT_AUTH_TOKENS", ""))
    for role, name in (("admin", "QUANT_AUTH_ADMIN_TOKEN"),
                       ("viewer", "QUANT_AUTH_VIEWER_TOKEN")):
        token = (env.get(name) or "").strip()
        if token and (token not in tokens or role == "admin"):
            tokens[token] = role
    return tokens


def auth_enabled(environ: Mapping[str, str] | None = None) -> bool:
    return bool(token_roles(environ))


def _match(token: str, tokens: dict[str, str]) -> str | None:
    role = None
    for candidate, candidate_role in tokens.items():
        if hmac.compare_digest(token, candidate):
            role = candidate_role
            if role == "admin":
                return role
    return role


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="missing or invalid bearer token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_auth(request: Request) -> None:
    """FastAPI 全局依赖：认证关闭直接放行；开启后按方法与角色判定。"""
    if request.url.path in PUBLIC_PATHS:
        return
    tokens = token_roles()
    if not tokens:
        return
    header = request.headers.get("authorization", "")
    scheme, _, credential = header.partition(" ")
    if scheme.lower() != "bearer" or not credential.strip():
        raise _unauthorized()
    role = _match(credential.strip(), tokens)
    if role is None:
        raise _unauthorized()
    if request.method.upper() not in READ_METHODS and role != "admin":
        raise HTTPException(status_code=403, detail="admin role required for writes")


__all__ = [
    "PUBLIC_PATHS",
    "READ_METHODS",
    "ROLES",
    "auth_enabled",
    "require_auth",
    "token_roles",
]
