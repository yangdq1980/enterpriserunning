"""MES 原子落地 replace_planned：幂等键、取消旧+建新、冻结窗口。"""
import unittest

import app.config as config_mod
from app.db import reset_registry, get_database
from app.migrations import migrate_all
from app.systems.mes import seed_if_empty, build_router


def _find_route(router, name_substr):
    for rt in router.routes:
        if name_substr in rt.name:
            return rt
    raise AssertionError(f"route containing {name_substr!r} not found")


class TestMesCommit(unittest.TestCase):
    def setUp(self):
        self.tmp = __import__("tempfile").mkdtemp(prefix="sched-mes-")
        os_mod = __import__("os")
        for k in ("APP_ENV", "SQLITE_DIR", "AUTH_ENABLED", "SIM_ENABLED",
                  "DATA_SOURCE"):
            os_mod.environ.pop(k, None)
        os_mod.environ["APP_ENV"] = "dev"
        os_mod.environ["SQLITE_DIR"] = self.tmp
        os_mod.environ["AUTH_ENABLED"] = "false"
        os_mod.environ["SIM_ENABLED"] = "false"
        os_mod.environ["DATA_SOURCE"] = "simulator"
        config_mod._settings = None
        reset_registry()
        migrate_all()
        seed_if_empty()
        self.router = build_router()
        self.handler = _find_route(self.router, "replace_planned").handler

    def _payload(self, key, assignments, **extra):
        p = {"idempotency_key": key, "plan_version": 1, "strategy": "EDD",
             "assignments": assignments}
        p.update(extra)
        return p

    def test_atomic_replace_creates(self):
        a = [{"order_id": 1, "machine_id": 1, "product_id": 1, "qty": 50,
              "processing_min": 30, "start_min": 0, "end_min": 30}]
        r = self.handler({}, self._payload("plan-1", a), {})
        self.assertFalse(r["idempotent"])
        self.assertEqual(r["created"], 1)
        self.assertEqual(r["cancelled"], 0)

    def test_idempotent_replay(self):
        a = [{"order_id": 1, "machine_id": 1, "product_id": 1, "qty": 50,
              "processing_min": 30, "start_min": 0, "end_min": 30}]
        self.handler({}, self._payload("plan-2", a), {})
        r2 = self.handler({}, self._payload("plan-2", a), {})
        self.assertTrue(r2["idempotent"])
        # 幂等重放返回首次落地的原始结果（created=1），而非 0 新建，且不重复建单
        self.assertEqual(r2["created"], 1)
        self.assertEqual(r2["frozen_order_ids"], [])
        # 不应因重放而重复插入工单
        db = get_database("mes")
        rows = db.query("SELECT COUNT(*) AS c FROM work_orders")
        self.assertEqual(int(rows[0]["c"]), 1)

    def test_frozen_window_preserves_early_orders(self):
        # 先排 v1（含一个早开工工单）
        a1 = [{"order_id": 1, "machine_id": 1, "product_id": 1, "qty": 50,
               "processing_min": 30, "start_min": 0, "end_min": 30},
              {"order_id": 2, "machine_id": 2, "product_id": 2, "qty": 40,
               "processing_min": 20, "start_min": 100, "end_min": 120}]
        self.handler({}, self._payload("v1", a1), {})
        # 冻结窗口 50：order1(0..30) 在窗口内保留，order2(100..120) 取消重排
        a2 = [{"order_id": 2, "machine_id": 2, "product_id": 2, "qty": 40,
               "processing_min": 20, "start_min": 200, "end_min": 220}]
        r = self.handler({}, self._payload("v2", a2, frozen_before=50), {})
        self.assertIn(1, r["frozen_order_ids"])
        self.assertNotIn(2, r["frozen_order_ids"])
        # order1 仍保留 planned 状态
        db = get_database("mes")
        row = db.query_one("SELECT status FROM work_orders WHERE order_id=1")
        self.assertEqual(row["status"], "planned")


if __name__ == "__main__":
    unittest.main()
