"""
结构化日志。

原实现把 HTTP 访问日志直接 `pass` 掉，生产环境等于没有可观测性。
这里改为标准 logging + 可切换 JSON 格式，并通过 contextvars 透传 request_id，
使一次请求在多个模块产生的日志可被串联检索（对接 ELK / Loki 无需额外适配）。
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import sys
import time
import uuid

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "request_id", default="-")
component_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "component", default="-")

_SENSITIVE_KEYS = ("api_key", "apikey", "authorization", "token", "password",
                   "secret", "llm_api_key")


def new_request_id() -> str:
    return uuid.uuid4().hex[:16]


def scrub(value):
    """对日志中的敏感字段做脱敏，避免密钥进入日志系统。"""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if any(s in str(k).lower() for s in _SENSITIVE_KEYS):
                out[k] = "***"
            else:
                out[k] = scrub(v)
        return out
    if isinstance(value, (list, tuple)):
        return [scrub(v) for v in value]
    return value


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(record.created))
                  + f".{int(record.msecs):03d}",
            "level": record.levelname,
            "logger": record.name,
            "component": component_var.get(),
            "request_id": request_id_var.get(),
            "message": record.getMessage(),
        }
        extra = getattr(record, "extra_fields", None)
        if extra:
            payload["fields"] = scrub(extra)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = time.strftime("%H:%M:%S", time.localtime(record.created))
        rid = request_id_var.get()
        rid_part = f" [{rid}]" if rid and rid != "-" else ""
        base = f"{ts} {record.levelname:<5} [{record.name}]{rid_part} {record.getMessage()}"
        extra = getattr(record, "extra_fields", None)
        if extra:
            base += " | " + json.dumps(scrub(extra), ensure_ascii=False)
        if record.exc_info:
            base += "\n" + self.formatException(record.exc_info)
        return base


_configured = False


def setup_logging(level: str = "INFO", fmt: str = "text") -> None:
    global _configured
    if _configured:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    # 避免 http.server 的默认 stderr 输出绕过统一格式
    logging.getLogger("http.server").propagate = True
    _configured = True


class _Adapter(logging.LoggerAdapter):
    """支持 log.info("msg", fields={...}) 的结构化字段写法。"""

    def process(self, msg, kwargs):
        fields = kwargs.pop("fields", None)
        if fields is not None:
            kwargs.setdefault("extra", {})["extra_fields"] = fields
        return msg, kwargs


def get_logger(name: str) -> _Adapter:
    return _Adapter(logging.getLogger(name), {})


def audit(logger, action: str, *, actor: str, target: str, result: str,
          detail: dict | None = None) -> None:
    """写操作审计日志。企业合规通常要求「谁、何时、对什么、做了什么、结果如何」。"""
    logger.info(
        f"AUDIT {action} target={target} result={result}",
        fields={"audit": True, "action": action, "actor": actor,
                "target": target, "result": result, "detail": scrub(detail or {}),
                "pid": os.getpid()},
    )
