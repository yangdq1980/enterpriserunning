"""
内部 HTTP 客户端。

**关键修正**：原实现（api.py）在上游返回 4xx/5xx 或网络异常时，把错误封装成
普通 dict 返回。调用方 `aggregate()` 拿到 `{"error": ...}` 后，`.get("orders", [])`
得到空列表，编排器据此认为「没有待排产订单」，进而可能撤销已下发的生产计划。
这是一条静默的数据损坏路径。

现在改为：失败即抛 `UpstreamError`，由调用方显式决策（跳过本轮 / 重试 / 告警）。
同时内置指数退避重试、超时控制、request_id 透传与指标埋点。
"""
from __future__ import annotations

import json
import random
import ssl
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

from app import metrics
from app.config import get_settings
from app.errors import UpstreamError
from app.logging_setup import get_logger, request_id_var

log = get_logger("httpclient")

_RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


class HttpClient:
    """带重试与超时的 JSON HTTP 客户端。"""

    def __init__(self, *, timeout_s: float | None = None, retries: int | None = None,
                 backoff_s: float | None = None, default_headers: Dict[str, str] | None = None,
                 verify_tls: bool = True, target: str = "internal"):
        s = get_settings()
        self.timeout_s = timeout_s if timeout_s is not None else s.request_timeout_s
        self.retries = retries if retries is not None else s.internal_retries
        self.backoff_s = backoff_s if backoff_s is not None else s.internal_backoff_s
        self.default_headers = dict(default_headers or {})
        self.target = target
        self._ssl_ctx = None
        if not verify_tls:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            self._ssl_ctx = ctx

    # ------------------------------------------------------------ 内部
    def _request(self, method: str, url: str, payload: Any = None,
                 headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

        merged = {"Content-Type": "application/json",
                  "Accept": "application/json",
                  "X-Request-Id": request_id_var.get()}
        merged.update(self.default_headers)
        merged.update(headers or {})

        attempt = 0
        last_error: Exception | None = None
        while attempt <= self.retries:
            attempt += 1
            metrics.upstream_calls_total.inc(target=self.target, method=method)
            started = time.perf_counter()
            try:
                req = urllib.request.Request(url, data=body, method=method)
                for key, value in merged.items():
                    if value:
                        req.add_header(key, value)
                kwargs = {"timeout": self.timeout_s}
                if self._ssl_ctx is not None:
                    kwargs["context"] = self._ssl_ctx
                with urllib.request.urlopen(req, **kwargs) as resp:
                    raw = resp.read().decode("utf-8") or "{}"
                    return json.loads(raw) if raw.strip() else {}
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    detail = exc.read().decode("utf-8")[:500]
                except Exception:
                    pass
                last_error = exc
                retryable = exc.code in _RETRYABLE_STATUS
                log.warning(
                    "上游返回错误状态",
                    fields={"url": url, "method": method, "status": exc.code,
                            "attempt": attempt, "retryable": retryable,
                            "body": detail})
                if not retryable:
                    metrics.upstream_failures_total.inc(
                        target=self.target, reason=f"http_{exc.code}")
                    raise UpstreamError(
                        f"上游返回 HTTP {exc.code}: {url}",
                        detail={"status": exc.code, "body": detail}) from exc
            except (urllib.error.URLError, TimeoutError, ConnectionError,
                    json.JSONDecodeError, OSError) as exc:
                last_error = exc
                log.warning("上游调用失败",
                            fields={"url": url, "method": method,
                                    "attempt": attempt, "error": str(exc)})
            finally:
                metrics.http_request_duration_seconds.observe(
                    time.perf_counter() - started,
                    target=self.target, method=method)

            if attempt <= self.retries:
                sleep_s = self.backoff_s * (2 ** (attempt - 1))
                sleep_s += random.uniform(0, self.backoff_s)  # 抖动，避免重试风暴
                time.sleep(min(sleep_s, 5.0))

        metrics.upstream_failures_total.inc(target=self.target, reason="exhausted")
        raise UpstreamError(
            f"上游调用失败（已重试 {self.retries} 次）: {method} {url}",
            detail={"error": str(last_error)}) from last_error

    # ------------------------------------------------------------ 公开
    def get(self, url: str, headers: Dict[str, str] | None = None) -> Dict[str, Any]:
        return self._request("GET", url, None, headers)

    def post(self, url: str, payload: Any = None,
             headers: Dict[str, str] | None = None) -> Dict[str, Any]:
        return self._request("POST", url, payload if payload is not None else {}, headers)

    def patch(self, url: str, payload: Any = None,
              headers: Dict[str, str] | None = None) -> Dict[str, Any]:
        return self._request("PATCH", url, payload if payload is not None else {}, headers)


_internal: HttpClient | None = None


def internal_client() -> HttpClient:
    """访问本平台内部服务（ERP/WMS/MES 模拟系统）的客户端，自带内部鉴权头。"""
    global _internal
    if _internal is None:
        s = get_settings()
        headers = {}
        if s.auth.enabled:
            # 内部服务间调用使用 admin 级密钥；未配置时由配置校验阶段拦截
            admin_key = next((k for k, r in s.auth.keys.items() if r == "admin"), "")
            if admin_key:
                headers[s.auth.header] = admin_key
        _internal = HttpClient(default_headers=headers, target="internal")
    return _internal


def reset_internal_client() -> None:
    global _internal
    _internal = None


# 便捷函数（保持与旧 api.py 相近的调用手感，但语义为「失败抛异常」）
def get(url: str) -> Dict[str, Any]:
    return internal_client().get(url)


def post(url: str, payload: Any = None) -> Dict[str, Any]:
    return internal_client().post(url, payload)


def patch(url: str, payload: Any = None) -> Dict[str, Any]:
    return internal_client().patch(url, payload)
