"""
轻量 JSON HTTP 路由框架（仅依赖标准库），用于各系统与编排服务的 REST API。
每个系统/服务使用独立的 Router 实例，绑定到各自的 server，避免路由串台。
"""
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs


class Router:
    def __init__(self):
        self.routes = []  # (method, compiled_pattern, func)

    def _dec(self, method: str, pattern: str):
        def decorator(func):
            self.routes.append((method.upper(), re.compile(pattern), func))
            return func
        return decorator

    def get(self, pattern: str):
        return self._dec("GET", pattern)

    def post(self, pattern: str):
        return self._dec("POST", pattern)

    def patch(self, pattern: str):
        return self._dec("PATCH", pattern)

    def dispatch(self, method, path):
        for m, pat, func in self.routes:
            if m == method:
                mt = pat.match(path)
                if mt:
                    return func, mt.groupdict()
        return None, None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    router: Router = None
    html_file: str = None  # 若设置，则对 /、/index.html、/dashboard.html 返回该 HTML

    def _serve_html(self):
        try:
            with open(self.html_file, "r", encoding="utf-8") as f:
                html = f.read()
        except Exception as e:
            html = f"<h1>dashboard.html not found: {e}</h1>"
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self._send(204, {})

    def do_GET(self):
        if self.html_file and self.path.split("?")[0] in ("/", "/index.html", "/dashboard.html"):
            self._serve_html()
            return
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PATCH(self):
        self._handle("PATCH")

    def _handle(self, method):
        parsed = urlparse(self.path)
        router = self.server.router
        func, params = router.dispatch(method, parsed.path)
        if func is None:
            self._send(404, {"error": "not_found", "path": parsed.path})
            return
        length = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            data = {}
        qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        try:
            result = func(params, data, qs)
        except Exception as e:  # 服务端错误不崩溃，返回 500 + 错误信息
            import traceback
            traceback.print_exc()
            self._send(500, {"error": str(e)})
            return
        self._send(200, result)

    def log_message(self, *a):
        pass


def run_server(port: int, router: Router, name: str = "server"):
    httpd = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    httpd.router = router
    print(f"[{name}] listening on http://127.0.0.1:{port}")
    httpd.serve_forever()
