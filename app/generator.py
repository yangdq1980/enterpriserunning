"""
实时数据生成器（仅在 SIM_ENABLED=true 时运行）。

模拟企业系统的数据流动：新订单、工单推进、设备扰动、物料补充。
生产环境这些数据由真实系统产生，因此本模块在生产配置下不启动。

相较原实现：改用适配器/批量接口（减少 HTTP 往返）、消耗物料走事务化 consume 接口、
异常隔离每类动作（某类失败不影响其他），并记录到统一事件流。
"""
from __future__ import annotations

import random
import time

from app import eventlog, simclock
from app.adapters import get_adapters
from app.catalog import BOM_BY_PRODUCT, MATERIALS, PRODUCT_NAME, PRODUCTS
from app.config import get_settings
from app.errors import UpstreamError
from app.logging_setup import get_logger

log = get_logger("generator")


class Generator:
    def __init__(self):
        self.sim = get_settings().simulation
        self.adapters = get_adapters()
        self._last_order_at = time.time()
        self._next_gap = random.uniform(self.sim.new_order_min_s,
                                        self.sim.new_order_max_s)
        self.running = True

    def _create_new_order(self) -> None:
        payload = {
            "product_id": random.randint(1, len(PRODUCTS)),
            "qty": random.randint(50, 400),
            "priority": random.choice([2, 3, 3, 4, 5]),
            "source": "simulator",
        }
        resp = self.adapters.erp.create_order(payload)
        order = resp.get("order")
        if order:
            eventlog.push(
                "order",
                f"新订单 #{order['id']} {PRODUCT_NAME.get(order['product_id'], '')} "
                f"×{order['qty']} 优先级{order['priority']}",
                {"order_id": order["id"]})

    def _advance_work_orders(self) -> None:
        now = simclock.now_abs()
        snapshot = self.adapters.mes.snapshot()
        work_orders = snapshot.get("work_orders", [])

        wo_status_updates = []
        machine_updates = []
        order_status_updates = []

        for wo in work_orders:
            if wo["status"] == "planned" and wo["start_min"] <= now:
                # 开工：事务化领料 + 设备置忙 + 订单在产
                needs = [{"material_id": mid, "qty": wo["qty"] * per}
                         for (mid, per) in BOM_BY_PRODUCT.get(wo["product_id"], [])]
                if needs:
                    result = self.adapters.wms.consume(
                        needs, ref_id=f"wo-{wo['id']}", actor="simulator")
                    for shortage in result.get("shortages", []):
                        eventlog.push(
                            "material",
                            f"物料短缺预警：工单#{wo['id']} 物料{shortage['material_id']} "
                            f"需求{shortage['required']:.0f} 现存{shortage['available']:.0f}",
                            {"material_id": shortage["material_id"]})
                wo_status_updates.append({"work_order_id": wo["id"], "status": "running"})
                machine_updates.append({"machine_id": wo["machine_id"],
                                        "status": "busy",
                                        "available_from": wo["end_min"]})
                order_status_updates.append({"order_id": wo["order_id"],
                                             "status": "in_production"})
                eventlog.push("wo", f"工单 #{wo['id']} 开工（设备{wo['machine_id']}）",
                              {"wo_id": wo["id"]})
            elif wo["status"] == "running" and wo["end_min"] <= now:
                wo_status_updates.append({"work_order_id": wo["id"], "status": "done"})
                machine_updates.append({"machine_id": wo["machine_id"],
                                        "status": "idle", "available_from": now})
                order_status_updates.append({"order_id": wo["order_id"],
                                             "status": "done"})
                eventlog.push("wo", f"工单 #{wo['id']} 完工", {"wo_id": wo["id"]})

        if wo_status_updates:
            self.adapters.mes.batch_update_work_orders(wo_status_updates)
        if machine_updates:
            self.adapters.mes.batch_update_machines(machine_updates)
        if order_status_updates:
            self.adapters.erp.batch_update_order_status(
                order_status_updates, actor="simulator", reason="工单推进")

    def _machine_cycle(self) -> None:
        now = simclock.now_abs()
        machines = self.adapters.mes.snapshot().get("machines", [])
        updates = []
        for m in machines:
            if m["status"] == "idle" and random.random() < self.sim.maintenance_prob:
                down = random.randint(60, 180)
                updates.append({"machine_id": m["id"], "status": "maintenance",
                                "available_from": now + down})
                self.adapters.mes.create_event(
                    {"machine_id": m["id"], "event_type": "maintenance",
                     "note": f"计划维护 {down} 分钟"})
                eventlog.push("machine",
                              f"设备 {m['name']} 进入维护（约{down}分钟）",
                              {"machine_id": m["id"]})
            elif m["status"] == "maintenance" and (m.get("available_from") or 0) <= now:
                updates.append({"machine_id": m["id"], "status": "idle",
                                "available_from": now})
                self.adapters.mes.create_event(
                    {"machine_id": m["id"], "event_type": "recover",
                     "note": "维护完成恢复"})
                eventlog.push("machine", f"设备 {m['name']} 维护完成，恢复空闲",
                              {"machine_id": m["id"]})
        if updates:
            self.adapters.mes.batch_update_machines(updates)

    def _replenish(self) -> None:
        if random.random() < self.sim.replenish_prob:
            material = random.choice(MATERIALS)
            add = random.randint(200, 1500)
            self.adapters.wms.adjust(material[0], add, reason="模拟采购到货",
                                     actor="simulator")
            eventlog.push("material",
                          f"库存补充：{material[1]} +{add}{material[2]}",
                          {"material_id": material[0]})

    def run(self) -> None:
        log.info("数据生成器启动", fields={"tick_s": self.sim.tick_s})
        while self.running:
            for action in (self._advance_work_orders, self._machine_cycle,
                           self._replenish):
                try:
                    action()
                except UpstreamError as exc:
                    log.warning("生成器动作上游失败",
                                fields={"action": action.__name__,
                                        "error": exc.message})
                except Exception:
                    log.error("生成器动作异常",
                              fields={"action": action.__name__}, exc_info=True)
            try:
                if time.time() - self._last_order_at >= self._next_gap:
                    self._create_new_order()
                    self._last_order_at = time.time()
                    self._next_gap = random.uniform(self.sim.new_order_min_s,
                                                    self.sim.new_order_max_s)
            except Exception:
                log.error("新订单生成异常", exc_info=True)
            time.sleep(self.sim.tick_s)

    def stop(self) -> None:
        self.running = False


def run() -> None:
    Generator().run()
