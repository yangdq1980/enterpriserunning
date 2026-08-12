"""求解 Agent：纯函数，验证多策略产出与字段契约（无需 IO）。"""
import unittest

from app.adapters.base import AggregatedContext
from app.agents.solver import solve
from app.agents.audit import decide
from app import config as config_mod


def _ctx():
    machines = [
        {"id": 1, "name": "CNC-1", "mtype": "CNC", "status": "idle",
         "available_from": 0, "capacity_per_hour": 60},
        {"id": 2, "name": "CNC-2", "mtype": "CNC", "status": "idle",
         "available_from": 0, "capacity_per_hour": 60},
        {"id": 3, "name": "ASSY-1", "mtype": "ASSY", "status": "idle",
         "available_from": 0, "capacity_per_hour": 50},
    ]
    orders = [
        {"order_id": 1, "product_id": 1, "product_name": "P1", "qty": 100,
         "due_date": 480, "priority": 3, "req_type": "CNC",
         "processing_minutes": 120, "material_needs": [], "created_at": 0},
        {"order_id": 2, "product_id": 1, "product_name": "P1", "qty": 80,
         "due_date": 600, "priority": 4, "req_type": "CNC",
         "processing_minutes": 90, "material_needs": [], "created_at": 10},
        {"order_id": 3, "product_id": 2, "product_name": "P2", "qty": 60,
         "due_date": 540, "priority": 2, "req_type": "ASSY",
         "processing_minutes": 70, "material_needs": [], "created_at": 5},
    ]
    return AggregatedContext(
        now=0, products={1: {}, 2: {}}, bom={}, inventory={},
        machines=machines, work_orders=[], orders=orders,
        pending_orders=orders, order_status_count={"pending": 3},
        pending_count=3, data_quality=1.0, quality_issues=[],
    )


class TestSolver(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        os_mod = __import__("os")
        os_mod.environ["APP_ENV"] = "dev"
        config_mod._settings = None

    def test_strategies_present(self):
        res = solve(_ctx())
        self.assertEqual(res["order_count"], 3)
        self.assertTrue(len(res["plans"]) >= 1)
        for plan in res["plans"]:
            self.assertIn("strategy", plan)
            self.assertIn("assignments", plan)
            self.assertIn("kpis", plan)

    def test_assignments_valid(self):
        res = solve(_ctx())
        plan = res["plans"][0]
        machine_ids = {1, 2, 3}
        for a in plan["assignments"]:
            self.assertIn(a["machine_id"], machine_ids)
            self.assertLessEqual(a["start_min"], a["end_min"])
            self.assertIn("processing_min", a)
            self.assertIn("qty", a)

    def test_no_double_booking_on_same_machine(self):
        res = solve(_ctx())
        for plan in res["plans"]:
            by_machine = {}
            for a in plan["assignments"]:
                # 同设备工单时间不重叠（调度基本正确性）
                spans = by_machine.setdefault(a["machine_id"], [])
                for (s, e) in spans:
                    self.assertFalse(a["start_min"] < e and a["end_min"] > s,
                                     "设备时间重叠")
                spans.append((a["start_min"], a["end_min"]))

    def test_audit_picks_a_plan(self):
        res = solve(_ctx())
        dec = decide(res)
        self.assertIsNotNone(dec["chosen_strategy"])
        self.assertIn(dec["chosen_strategy"], [p["strategy"] for p in res["plans"]])
        self.assertEqual(dec["chosen_plan"]["strategy"], dec["chosen_strategy"])


if __name__ == "__main__":
    unittest.main()
