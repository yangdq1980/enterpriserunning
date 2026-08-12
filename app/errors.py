"""
统一错误模型。

设计意图：把「业务校验失败」「鉴权失败」「上游系统不可用」「配置非法」区分开，
使调用方能够按类型决策（重试 / 拒绝 / 降级 / 快速失败），而不是靠解析错误字符串。

这是本次重构的关键修正之一：原实现中 HTTP 客户端把上游故障也返回成普通 dict，
导致编排器无法区分「上游挂了」与「确实没有数据」，进而基于空数据做出错误的排产落地。
"""
from __future__ import annotations


class AppError(Exception):
    """应用异常基类。"""

    http_status = 500
    code = "internal_error"

    def __init__(self, message: str, *, detail: dict | None = None):
        super().__init__(message)
        self.message = message
        self.detail = detail or {}

    def to_dict(self) -> dict:
        return {"error": self.code, "message": self.message, "detail": self.detail}


class ConfigError(AppError):
    """配置缺失或非法。启动期抛出，禁止带着非法配置继续运行。"""

    http_status = 500
    code = "config_error"


class ValidationError(AppError):
    """入参校验失败。"""

    http_status = 400
    code = "validation_error"


class AuthError(AppError):
    """鉴权失败：凭据缺失或无效。"""

    http_status = 401
    code = "unauthorized"


class ForbiddenError(AppError):
    """鉴权通过但权限不足。"""

    http_status = 403
    code = "forbidden"


class NotFoundError(AppError):
    """资源不存在。"""

    http_status = 404
    code = "not_found"


class ConflictError(AppError):
    """并发冲突或幂等冲突。"""

    http_status = 409
    code = "conflict"


class UpstreamError(AppError):
    """上游系统（ERP/WMS/MES 或真实企业系统）调用失败。

    编排器捕获此异常后必须放弃本轮排产落地，避免用不完整数据覆盖生产计划。
    """

    http_status = 502
    code = "upstream_error"


class DataIntegrityError(AppError):
    """采集到的数据未通过完整性校验，不可用于排产决策。"""

    http_status = 422
    code = "data_integrity_error"
