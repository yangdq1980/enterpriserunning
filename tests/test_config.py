"""配置中心：重点验证「启动期强校验」——宁可拒绝启动，也不带危险配置进入生产。"""
import unittest

from app import config as config_mod
from app.errors import ConfigError


class TestConfigValidation(unittest.TestCase):

    def test_prod_rejects_disabled_auth(self):
        os_env = {
            "APP_ENV": "prod",
            "AUTH_ENABLED": "false",
        }
        for k, v in os_env.items():
            __import__("os").environ[k] = v
        # 生产禁止关闭鉴权（即使其它校验先触发，结果仍是 ConfigError）
        with self.assertRaises(ConfigError):
            config_mod.build_settings()
        for k in os_env:
            __import__("os").environ.pop(k, None)

    def test_prod_rejects_cors_wildcard(self):
        env = {
            "APP_ENV": "prod",
            "AUTH_ENABLED": "true",
            "API_KEYS": "rk:reader,wk:writer,ak:admin",
            "CORS_ORIGINS": "*",
            "DATA_SOURCE": "rest",
            "UPSTREAM_ERP_URL": "http://e:1",
            "UPSTREAM_WMS_URL": "http://w:1",
            "UPSTREAM_MES_URL": "http://m:1",
        }
        os_mod = __import__("os")
        for k, v in env.items():
            os_mod.environ[k] = v
        try:
            with self.assertRaises(ConfigError):
                config_mod.build_settings()
        finally:
            for k in env:
                os_mod.environ.pop(k, None)

    def test_prod_requires_rest_datasource(self):
        env = {
            "APP_ENV": "prod",
            "AUTH_ENABLED": "true",
            "API_KEYS": "rk:reader,wk:writer,ak:admin",
            "CORS_ORIGINS": "https://x.example.com",
            "DATA_SOURCE": "simulator",
            "SIM_ENABLED": "false",
        }
        os_mod = __import__("os")
        for k, v in env.items():
            os_mod.environ[k] = v
        try:
            with self.assertRaises(ConfigError):
                config_mod.build_settings()
        finally:
            for k in env:
                os_mod.environ.pop(k, None)

    def test_valid_prod_passes(self):
        env = {
            "APP_ENV": "prod",
            "AUTH_ENABLED": "true",
            "API_KEYS": "rk:reader,wk:writer,ak:admin",
            "CORS_ORIGINS": "https://x.example.com",
            "DATA_SOURCE": "rest",
            "UPSTREAM_ERP_URL": "http://e:1",
            "UPSTREAM_WMS_URL": "http://w:1",
            "UPSTREAM_MES_URL": "http://m:1",
            "SIM_ENABLED": "false",
        }
        os_mod = __import__("os")
        for k, v in env.items():
            os_mod.environ[k] = v
        try:
            s = config_mod.build_settings()
            self.assertTrue(s.auth.enabled)
            self.assertEqual(s.auth.role_of("rk"), "reader")
            self.assertEqual(s.auth.role_of("ak"), "admin")
            self.assertFalse(s.simulation.enabled)
        finally:
            for k in env:
                os_mod.environ.pop(k, None)

    def test_dev_defaults_bind_localhost(self):
        os_mod = __import__("os")
        os_mod.environ["APP_ENV"] = "dev"
        try:
            s = config_mod.build_settings()
            self.assertEqual(s.bind_host, "127.0.0.1")
            # dev 默认不要求鉴权
            self.assertFalse(s.auth.enabled)
        finally:
            os_mod.environ.pop("APP_ENV", None)


if __name__ == "__main__":
    unittest.main()
