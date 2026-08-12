"""测试公共工具：隔离配置与数据库，避免用例间相互污染。"""
import os
import socket
import tempfile
import unittest

import app.config as config_mod
from app.db import reset_registry


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class AppTestCase(unittest.TestCase):
    """每个用例使用独立临时数据目录与干净的单例缓存。"""

    ENV_KEYS = [
        "APP_ENV", "APP_NAME", "BIND_HOST", "DB_BACKEND", "SQLITE_DIR",
        "AUTH_ENABLED", "API_KEYS", "CORS_ORIGINS", "DATA_SOURCE",
        "SIM_ENABLED", "SIM_INITIAL_ORDERS", "SIM_NEW_ORDER_MIN_S",
        "SIM_NEW_ORDER_MAX_S", "METRICS_ENABLED", "ERP_PORT", "WMS_PORT",
        "MES_PORT", "ORCH_PORT", "ERP_URL", "WMS_URL", "MES_URL",
        "SCHED_MIN_DATA_QUALITY",
    ]

    def setUp(self):
        self._saved = {k: os.environ.get(k) for k in self.ENV_KEYS}
        self._tmp = tempfile.mkdtemp(prefix="sched-test-")
        for k in self.ENV_KEYS:
            os.environ.pop(k, None)
        config_mod._settings = None
        reset_registry()

    def tearDown(self):
        config_mod._settings = None
        reset_registry()
        for k in self.ENV_KEYS:
            if self._saved[k] is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = self._saved[k]

    def set_env(self, **kw):
        for k, v in kw.items():
            os.environ[k] = str(v)
        config_mod._settings = None
        reset_registry()
        return self._tmp
