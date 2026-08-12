"""鉴权与授权：API Key 认证、角色分级、CORS 白名单。"""
import unittest

from app import security
from app.config import AuthSettings
from app.errors import AuthError, ForbiddenError


def _auth(enabled=True, keys=None, cors=None):
    return AuthSettings(
        enabled=enabled,
        keys=keys or {"reader-key": "reader", "writer-key": "writer",
                      "admin-key": "admin"},
        header="X-API-Key",
        cors_origins=cors or ["https://x.example.com"],
        audit_enabled=True,
    )


class TestAuth(unittest.TestCase):

    def test_disabled_returns_anonymous(self):
        p = security.authenticate(_auth(enabled=False), {})
        self.assertEqual(p.role, "admin")  # 关闭时放行全部（仅 dev）

    def test_valid_key_role(self):
        p = security.authenticate(_auth(), {"X-API-Key": "writer-key"})
        self.assertEqual(p.role, "writer")

    def test_bearer_header_accepted(self):
        p = security.authenticate(_auth(), {"Authorization": "Bearer admin-key"})
        self.assertEqual(p.role, "admin")

    def test_wrong_key_rejected(self):
        with self.assertRaises(AuthError):
            security.authenticate(_auth(), {"X-API-Key": "evil"})

    def test_authorize_levels(self):
        reader = security.authenticate(_auth(), {"X-API-Key": "reader-key"})
        security.authorize(reader, "reader")          # ok
        security.authorize(reader, "public")          # ok
        with self.assertRaises(ForbiddenError):
            security.authorize(reader, "writer")
        admin = security.authenticate(_auth(), {"X-API-Key": "admin-key"})
        security.authorize(admin, "admin")             # ok

    def test_cors_whitelist(self):
        headers = security.cors_headers(_auth(), "https://x.example.com")
        self.assertEqual(headers["Access-Control-Allow-Origin"], "https://x.example.com")
        # 非白名单来源不下发跨域许可
        self.assertEqual(security.cors_headers(_auth(), "https://evil.com"), {})

    def test_cors_wildcard_blocked_in_prod(self):
        s = _auth(enabled=True, cors=["*"])
        # 生产配置校验会拒绝 CORS=*；此处仅验证函数对 * 的处理（下发通配）
        headers = security.cors_headers(s, "https://anything.com")
        self.assertEqual(headers["Access-Control-Allow-Origin"], "*")


if __name__ == "__main__":
    unittest.main()
