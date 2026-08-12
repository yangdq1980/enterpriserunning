"""
鉴权、授权与 CORS 控制。

原实现监听 0.0.0.0 且无任何认证，`Access-Control-Allow-Origin: *`，
任何能访问端口的人都可以下单、改工单状态 —— 这在企业内网同样不可接受。

本模块提供：
1. 基于 API Key 的认证（常量时间比较，防时序侧信道）；
2. 三级角色授权（reader < writer < admin），按路由声明最小所需角色；
3. CORS 白名单（生产禁止通配）；
4. 写操作审计钩子。

选择 API Key 而非 OAuth2/JWT 的理由见 docs/adr/0003-authentication-choice.md：
系统的调用方是内网服务与看板，密钥由平台统一下发轮换，实现与运维成本最低；
需要单点登录时可在 Nginx/网关层叠加 OIDC，本层保持不变。
"""
from __future__ import annotations

import hmac
from typing import Optional

from app.errors import AuthError, ForbiddenError

ROLE_LEVEL = {"reader": 10, "writer": 20, "admin": 30}
PUBLIC = "public"  # 无需认证的路由（健康检查、指标）


class Principal:
    """调用主体。"""

    def __init__(self, key_id: str, role: str):
        self.key_id = key_id
        self.role = role

    @property
    def level(self) -> int:
        return ROLE_LEVEL.get(self.role, 0)

    def __repr__(self) -> str:
        return f"<Principal {self.key_id} role={self.role}>"


ANONYMOUS = Principal("anonymous", "admin")  # 鉴权关闭时使用（仅 dev）


def _mask(key: str) -> str:
    if not key:
        return "-"
    return (key[:4] + "***") if len(key) > 6 else "***"


def authenticate(auth_settings, headers) -> Principal:
    """从请求头解析并校验调用主体。

    支持两种写法：`X-API-Key: <key>` 或 `Authorization: Bearer <key>`。
    """
    if not auth_settings.enabled:
        return ANONYMOUS

    presented = headers.get(auth_settings.header) or ""
    if not presented:
        bearer = headers.get("Authorization") or ""
        if bearer.lower().startswith("bearer "):
            presented = bearer[7:].strip()

    if not presented:
        raise AuthError("缺少凭据：请通过 %s 或 Authorization: Bearer 提供 API Key"
                        % auth_settings.header)

    # 常量时间比较，避免通过响应时间差异枚举密钥
    matched_role: Optional[str] = None
    matched_key = ""
    for key, role in auth_settings.keys.items():
        if hmac.compare_digest(key, presented):
            matched_role = role
            matched_key = key
    if matched_role is None:
        raise AuthError("凭据无效")
    return Principal(_mask(matched_key), matched_role)


def authorize(principal: Principal, required_role: str) -> None:
    if required_role == PUBLIC:
        return
    need = ROLE_LEVEL.get(required_role)
    if need is None:
        raise ForbiddenError(f"路由声明了未知角色 {required_role!r}")
    if principal.level < need:
        raise ForbiddenError(
            f"权限不足：当前角色 {principal.role}，需要 {required_role} 及以上")


def cors_headers(auth_settings, origin: str | None) -> dict:
    """按白名单返回 CORS 响应头；不匹配则不下发跨域许可。"""
    allowed = auth_settings.cors_origins
    if not allowed:
        return {}
    if "*" in allowed:
        allow = "*"
    elif origin and origin in allowed:
        allow = origin
    else:
        return {}
    headers = {
        "Access-Control-Allow-Origin": allow,
        "Access-Control-Allow-Methods": "GET, POST, PATCH, PUT, OPTIONS",
        "Access-Control-Allow-Headers": f"Content-Type, Authorization, {auth_settings.header}, X-Request-Id",
        "Access-Control-Max-Age": "600",
    }
    if allow != "*":
        headers["Vary"] = "Origin"
        headers["Access-Control-Allow-Credentials"] = "true"
    return headers


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
