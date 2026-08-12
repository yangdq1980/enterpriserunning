"""
轻量 HTTP 服务框架（标准库实现）。

相较原实现新增的生产必备能力：
- 中间件链：request_id 生成/透传 → 访问日志 → 鉴权授权 → 指标埋点 → 统一错误映射；
- 路由级最小权限声明（`role=`），默认写操作需要 writer 角色；
- 请求体大小上限，防止超大 payload 打满内存；
- CORS 白名单（替换原来的 `*`）与基础安全响应头；
- 静态文件服务带路径穿越防护与正确 Content-Type；
- 优雅停机：收到 SIGTERM/SIGINT 时停止接收新连接并退出（容器滚动更新必需）。
"""
from __future__ import annotations

import json
import os
import re
import signal
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

from app import metrics, security
from app.config import get_settings
from app.errors import AppError, ValidationError
from app.logging_setup import (audit, component_var, get_logger, new_request_id,
                               request_id_var)

log = get_logger("http")

MAX_BODY_BYTES = 2 * 1024 * 1024  # 2MB

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".map": "application/json; charset=utf-8",
}

WRITE_METHODS = {"POST", "PATCH", "PUT", "DELETE"}


class RawResponse:
    """绕过 JSON 封装的原始响应（用于 Prometheus 指标等纯文本端点）。"""

    def __init__(self, body: bytes, content_type: str, status: int = 200,
                 extra_headers: Dict[str, str] | None = None):
        self.body = body
        self.content_type = content_type
        self.status = status
        self.extra_headers = extra_headers or {}


class Route:
    __slots__ = ("method", "pattern", "handler", "role", "name")

    def __init__(self, method: str, pattern: str, handler: Callable, role: str, name: str):
        self.method = method.upper()
        self.pattern = re.compile(f"^{pattern}$")
        self.handler = handler
        self.role = role
        self.name = name


class Router:
    """路由表。每个服务持有独立实例，从根本上避免路由串台。"""

    def __init__(self, component: str, static_dir: str | None = None,
                 index_file: str | None = None):
        self.component = component
        self.static_dir = static_dir
        self.index_file = index_file
        self.routes: List[Route] = []

    def _register(self, method: str, pattern: str, role: str):
        def decorator(func: Callable):
            self.routes.append(Route(method, pattern, func, role, func.__name__))
            return func
        return decorator

    def get(self, pattern: str, role: str = "reader"):
        return self._register("GET", pattern, role)

    def post(self, pattern: str, role: str = "writer"):
        return self._register("POST", pattern, role)

    def patch(self, pattern: str, role: str = "writer"):
        return self._register("PATCH", pattern, role)

    def put(self, pattern: str, role: str = "writer"):
        return self._register("PUT", pattern, role)

    def public_get(self, pattern: str):
        return self._register("GET", pattern, security.PUBLIC)

    def dispatch(self, method: str, path: str) -> Tuple[Optional[Route], Dict[str, str]]:
        for route in self.routes:
            if route.method != method:
                continue
            match = route.pattern.match(path)
            if match:
                return route, match.groupdict()
        return None, {}

    def describe(self) -> List[dict]:
        return [{"method": r.method, "path": r.pattern.pattern.strip("^$"),
                 "role": r.role, "handler": r.name} for r in self.routes]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "SmartScheduling"
    sys_version = ""

    # ------------------------------------------------------------ 响应
    def _write(self, code: int, body: bytes, content_type: str,
               extra_headers: Dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Request-Id", request_id_var.get())
        for key, value in security.SECURITY_HEADERS.items():
            self.send_header(key, value)
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj, extra_headers: Dict[str, str] | None = None) -> None:
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self._json_len = len(body)
        self._write(code, body, "application/json; charset=utf-8", extra_headers)

    def _cors(self) -> Dict[str, str]:
        return security.cors_headers(get_settings().auth, self.headers.get("Origin"))

    # ------------------------------------------------------------ 静态资源
    def _serve_static(self, rel_path: str) -> bool:
        router: Router = self.server.router
        if not router.static_dir:
            return False
        if rel_path in ("", "/", "/index.html", "/dashboard.html"):
            rel_path = router.index_file or "index.html"
        rel_path = unquote(rel_path).lstrip("/")
        root = os.path.abspath(router.static_dir)
        target = os.path.abspath(os.path.join(root, rel_path))
        # 路径穿越防护：解析后的绝对路径必须仍在静态根目录内
        if not target.startswith(root + os.sep) and target != root:
            self._json(403, {"error": "forbidden", "message": "非法路径"}, self._cors())
            return True
        if not os.path.isfile(target):
            return False
        ext = os.path.splitext(target)[1].lower()
        with open(target, "rb") as fh:
            body = fh.read()
        headers = self._cors()
        headers["Cache-Control"] = "no-cache" if ext == ".html" else "public, max-age=300"
        self._write(200, body, CONTENT_TYPES.get(ext, "application/octet-stream"), headers)
        return True

    # ------------------------------------------------------------ 方法入口
    def do_OPTIONS(self):
        request_id_var.set(self.headers.get("X-Request-Id") or new_request_id())
        self._write(204, b"", "text/plain", self._cors())

    def do_GET(self):
        self._process("GET")

    def do_HEAD(self):
        self._process("HEAD")

    def do_POST(self):
        self._process("POST")

    def do_PATCH(self):
        self._process("PATCH")

    def do_PUT(self):
        self._process("PUT")

    # ------------------------------------------------------------ 核心处理
    def _process(self, method: str):
        router: Router = self.server.router
        component_var.set(router.component)
        request_id_var.set(self.headers.get("X-Request-Id") or new_request_id())
        started = time.perf_counter()
        parsed = urlparse(self.path)
        path = parsed.path
        status = 500
        try:
            lookup_method = "GET" if method == "HEAD" else method
            route, params = router.dispatch(lookup_method, path)
            if route is None:
                if lookup_method == "GET" and self._serve_static(path):
                    status = 200
                    return
                status = 404
                self._json(404, {"error": "not_found", "path": path}, self._cors())
                return

            settings = get_settings()
            principal = security.authenticate(settings.auth, self.headers)
            security.authorize(principal, route.role)

            payload = self._read_json()
            query = {k: v[0] for k, v in parse_qs(parsed.query).items()}

            result = route.handler(params, payload, query)
            if isinstance(result, RawResponse):
                status = result.status
                self._write(status, result.body, result.content_type, result.extra_headers)
            else:
                status = 200
                self._json(200, result if result is not None else {}, self._cors())

            if settings.auth.audit_enabled and method in WRITE_METHODS:
                audit(log, f"{method} {path}", actor=principal.key_id,
                      target=path, result="success",
                      detail={"params": params, "payload": payload})
        except AppError as exc:
            status = exc.http_status
            log.warning("请求被拒绝",
                        fields={"path": path, "method": method,
                                "code": exc.code, "message": exc.message})
            self._json(status, exc.to_dict(), self._cors())
        except BrokenPipeError:
            status = 499
        except Exception as exc:  # 兜底：任何未预期异常都不得让服务崩溃
            status = 500
            log.error("请求处理异常", fields={"path": path, "method": method},
                      exc_info=True)
            self._json(500, {"error": "internal_error", "message": str(exc)},
                       self._cors())
        finally:
            elapsed = time.perf_counter() - started
            metrics.http_requests_total.inc(
                component=router.component, method=method,
                path=_normalize_path(path), status=str(status))
            metrics.http_request_duration_seconds.observe(
                elapsed, component=router.component, target="server", method=method)
            if elapsed > 1.0:
                log.warning("慢请求", fields={"path": path, "method": method,
                                             "elapsed_ms": round(elapsed * 1000, 1)})

    def _read_json(self) -> dict:
        length_raw = self.headers.get("Content-Length") or "0"
        try:
            length = int(length_raw)
        except ValueError:
            raise ValidationError("Content-Length 非法")
        if length > MAX_BODY_BYTES:
            raise ValidationError(f"请求体过大（上限 {MAX_BODY_BYTES} 字节）")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError(f"请求体不是合法 JSON：{exc}") from exc
        if not isinstance(data, dict):
            raise ValidationError("请求体必须是 JSON 对象")
        return data

    def log_message(self, fmt, *args):
        # 统一走结构化日志，不再输出到 stderr
        log.debug("access " + (fmt % args))


_ID_SEGMENT = re.compile(r"/\d+")


def _normalize_path(path: str) -> str:
    """把 /orders/123 归一化为 /orders/:id，避免指标标签基数爆炸。"""
    return _ID_SEGMENT.sub("/:id", path)


class GracefulServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128
    router: Router

    def handle_error(self, request, client_address):
        # 客户端提前断开属常见情况，不打印完整堆栈污染日志
        log.debug("连接异常", fields={"client": str(client_address)})


def create_server(host: str, port: int, router: Router) -> GracefulServer:
    try:
        httpd = GracefulServer((host, port), Handler)
    except OSError as exc:
        raise AppError(f"端口 {host}:{port} 绑定失败：{exc}") from exc
    httpd.router = router
    return httpd


def run_server(host: str, port: int, router: Router, name: str = "server",
               ready_event: threading.Event | None = None) -> None:
    httpd = create_server(host, port, router)
    log.info("服务已启动", fields={"component": name, "bind": f"{host}:{port}",
                                 "routes": len(router.routes)})
    if ready_event is not None:
        ready_event.set()
    try:
        httpd.serve_forever(poll_interval=0.3)
    finally:
        httpd.server_close()
        log.info("服务已停止", fields={"component": name})


def install_signal_handlers(servers: List[GracefulServer], on_stop=None) -> None:
    """容器滚动更新 / systemd restart 时需要优雅停机。"""
    stopping = threading.Event()

    def _handler(signum, frame):
        if stopping.is_set():
            return
        stopping.set()
        log.info("收到停机信号，开始优雅停机", fields={"signal": signum})
        if on_stop:
            try:
                on_stop()
            except Exception:
                log.error("停机钩子执行失败", exc_info=True)
        for httpd in servers:
            threading.Thread(target=httpd.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handler)
        except (ValueError, OSError):
            pass  # 非主线程或平台不支持时跳过


def wait_for_port(host: str, port: int, timeout_s: float = 20.0) -> bool:
    """等待依赖服务端口就绪。角色化部署时编排器需要等三套系统起来。"""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(1.0)
            if sock.connect_ex((host, port)) == 0:
                return True
        time.sleep(0.3)
    return False


def attach_metrics(router: Router, *, path: str = "/metrics") -> None:
    """为任意服务挂载 Prometheus 文本指标端点（无需鉴权，供 scrapers 拉取）。

    指标是否对外暴露由 `METRICS_ENABLED` 控制；禁用时返回 404 而非空文本，
    避免监控误判为「目标存在但无数据」。
    """
    from app import metrics as _metrics
    from app.config import get_settings as _get_settings
    from app.errors import NotFoundError

    @router.public_get(path)
    def _metrics_endpoint(p, d, q):
        if not _get_settings().metrics_enabled:
            raise NotFoundError("指标端点未启用（METRICS_ENABLED=false）")
        body = _metrics.render().encode("utf-8")
        return RawResponse(
            body,
            "text/plain; version=0.0.4; charset=utf-8",
            extra_headers=security.SECURITY_HEADERS,
        )
