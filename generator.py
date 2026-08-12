"""
实时数据生成器：模拟企业真实系统的数据流动。
- ERP：持续产生新订单（插单/新单来源）
- MES：工单随仿真时钟推进（计划→运行→完成）、设备偶发维护/恢复
- WMS：工单开工时按 BOM 消耗物料、库存偶发补充
所有写入均通过三套系统的 REST API 完成（体现“通过 API 调用实现”）。
"""
import time
import random
from config import ERP_URL, WMS_URL, MES_URL
from catalog import PRODUCTS, MATERIALS
import simclock
import api
import eventlog

# 产品 -> BOM 映射
BOM = {p[0]: p[5] for p in PRODUCTS}
PRODUCT_NAME = {p[0]: p[2] for p in PRODUCTS}

NEW_ORDER_EVERY = (8, 16)      # 真实秒：每隔多久来一个新订单
MAINT_PROB = 0.10              # 每次循环空闲设备转维护的概率
RECOVER_CHECK = True
REPLENISH_PROB = 0.25          # 每次循环补充库存的概率


def create_new_order():
    pid = random.randint(1, len(PRODUCTS))
    qty = random.randint(50, 400)
    prio = random.choice([2, 3, 3, 4, 5])
    resp = api.post(f"{ERP_URL}/orders",
                    {"product_id": pid, "qty": qty, "priority": prio})
    if "order" in resp:
        o = resp["order"]
        eventlog.push("order", f"新订单 #{o['id']} {PRODUCT_NAME.get(o['product_id'],'')} ×{o['qty']} 优先级{o['priority']}",
                      {"order_id": o["id"]})
    return resp


def advance_work_orders():
    now = simclock.now_abs()
    wos = api.get(f"{MES_URL}/work_orders").get("work_orders", [])
    inv = {i["material_id"]: i["qty"] for i in api.get(f"{WMS_URL}/inventory").get("inventory", [])}
    for wo in wos:
        if wo["status"] == "planned" and wo["start_min"] <= now:
            # 开工：消耗物料 + 设备置忙
            pid = wo["product_id"]
            for (mid, per) in BOM.get(pid, []):
                need = wo["qty"] * per
                avail = inv.get(mid, 0)
                consume = min(need, max(avail, 0))
                if consume > 0:
                    api.patch(f"{WMS_URL}/inventory/{mid}", {"delta": -consume})
                    inv[mid] = avail - consume
                if avail < need:
                    eventlog.push("material", f"物料短缺预警：产品{PRODUCT_NAME.get(pid,'')} 缺料(物料{mid})",
                                  {"material_id": mid})
            api.patch(f"{MES_URL}/work_orders/{wo['id']}", {"status": "running"})
            api.patch(f"{MES_URL}/machines/{wo['machine_id']}",
                      {"status": "busy", "available_from": wo["end_min"]})
            api.patch(f"{ERP_URL}/orders/{wo['order_id']}", {"status": "in_production"})
            eventlog.push("wo", f"工单 #{wo['id']} 开工（设备{wo['machine_id']}）", {"wo_id": wo["id"]})
        elif wo["status"] == "running" and wo["end_min"] <= now:
            api.patch(f"{MES_URL}/work_orders/{wo['id']}", {"status": "done"})
            api.patch(f"{MES_URL}/machines/{wo['machine_id']}",
                      {"status": "idle", "available_from": now})
            api.patch(f"{ERP_URL}/orders/{wo['order_id']}", {"status": "done"})
            eventlog.push("wo", f"工单 #{wo['id']} 完工", {"wo_id": wo["id"]})


def machine_cycle():
    now = simclock.now_abs()
    machines = api.get(f"{MES_URL}/machines").get("machines", [])
    for m in machines:
        if m["status"] == "idle":
            if random.random() < MAINT_PROB:
                down = random.randint(60, 180)  # 仿真分钟
                api.patch(f"{MES_URL}/machines/{m['id']}",
                          {"status": "maintenance", "available_from": now + down})
                api.post(f"{MES_URL}/events",
                         {"machine_id": m["id"], "event_type": "maintenance",
                          "note": f"计划维护 {down:.0f} 分钟"})
                eventlog.push("machine", f"设备 {m['name']} 进入维护（约{down:.0f}仿真分钟）",
                              {"machine_id": m["id"]})
        elif m["status"] == "maintenance" and m["available_from"] <= now:
            api.patch(f"{MES_URL}/machines/{m['id']}", {"status": "idle", "available_from": now})
            api.post(f"{MES_URL}/events",
                     {"machine_id": m["id"], "event_type": "recover", "note": "维护完成恢复"})
            eventlog.push("machine", f"设备 {m['name']} 维护完成，恢复空闲", {"machine_id": m["id"]})


def replenish():
    if random.random() < REPLENISH_PROB:
        mid = random.randint(1, len(MATERIALS))
        add = random.randint(200, 1500)
        api.patch(f"{WMS_URL}/inventory/{mid}", {"delta": add})
        eventlog.push("material", f"库存补充：物料{MATERIALS[mid-1][1]} +{add}{MATERIALS[mid-1][2]}",
                      {"material_id": mid})


def run():
    print("[generator] started")
    last_order = time.time()
    while True:
        try:
            advance_work_orders()
            machine_cycle()
            replenish()
            if time.time() - last_order >= random.uniform(*NEW_ORDER_EVERY):
                create_new_order()
                last_order = time.time()
        except Exception as e:
            eventlog.push("error", f"generator异常: {e}")
        time.sleep(3)
