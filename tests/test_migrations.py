"""数据库迁移：幂等、可重放、版本状态一致。"""
import unittest

import app.config as config_mod
from app.migrations import migrate_all, status, reset
from tests import AppTestCase


class TestMigrations(AppTestCase):

    def test_migrate_idempotent(self):
        self.set_env(APP_ENV="dev", AUTH_ENABLED="false",
                     SIM_ENABLED="false", DATA_SOURCE="simulator",
                     SQLITE_DIR=self._tmp)
        first = migrate_all()
        second = migrate_all()
        # 首次应应用全部迁移版本；重放时均已应用，故返回空列表
        # （migrate_all 语义：仅返回「本次新应用」的版本，因此重放为空即幂等成立）
        self.assertTrue(all(len(v) > 0 for v in first.values()),
                        f"首次迁移应应用全部版本，实际：{first}")
        self.assertEqual(second, {'erp': [], 'wms': [], 'mes': [], 'platform': []})
        st = status()
        for name, info in st.items():
            self.assertEqual(info["current"], info["target"],
                             f"{name} 迁移未全部应用")

    def test_reset_then_migrate(self):
        self.set_env(APP_ENV="dev", AUTH_ENABLED="false",
                     SIM_ENABLED="false", DATA_SOURCE="simulator",
                     SQLITE_DIR=self._tmp)
        migrate_all()
        reset("erp")
        st = status()
        self.assertEqual(st["erp"]["current"], 0)
        migrate_all()
        self.assertEqual(status()["erp"]["current"],
                         status()["erp"]["target"])


if __name__ == "__main__":
    unittest.main()
