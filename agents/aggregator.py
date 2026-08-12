"""
汇总 Agent：调用三个采集 Agent，将 ERP/WMS/MES 的异构数据聚合为统一的排产上下文。
输出供求解 Agent 使用。
"""
from agents.collector import erp_collector, wms_collector, mes_collector
import simclock


def aggregate():
    erp = erp_collector()
    wms = wms_collector()
    mes = mes_collector()

    # 产品主数据
    products = {p["id"]: p for p in erp.get("products", [])}
    bom = {}
    for b in erp.get("bom", []):
        bom.setdefault(b["product_id"], []).append((b["material_id"], b["qty_per_unit"]))

    inventory = {i["material_id"]: i["qty"] for i in wms.get("inventory", [])}
    machines = mes.get("machines", [])
    work_orders = mes.get("work_orders", [])

    # 待排产订单（ERP 中 status=pending）
    pending = []
    for o in erp.get("orders", []):
        if o["status"] != "pending":
            continue
        p = products.get(o["product_id"])
        if not p:
            continue
        proc = o["qty"] * float(p["std_min_per_unit"])
        needs = [(mid, o["qty"] * qpu) for (mid, qpu) in bom.get(o["product_id"], [])]
        pending.append({
            "order_id": o["id"],
            "product_id": o["product_id"],
            "product_name": p["name"],
            "req_type": p["req_type"],
            "qty": o["qty"],
            "processing_minutes": proc,
            "material_needs": needs,
            "due_date": o["due_date"],
            "priority": o["priority"],
            "created_at": o["created_at"],
            "customer_id": o["customer_id"],
        })

    # 统计
    status_count = {}
    for o in erp.get("orders", []):
        status_count[o["status"]] = status_count.get(o["status"], 0) + 1

    now = simclock.now_abs()
    context = {
        "now": now,
        "orders": erp.get("orders", []),
        "products": products,
        "bom": bom,
        "inventory": inventory,
        "machines": machines,
        "work_orders": work_orders,
        "pending_orders": pending,
        "order_status_count": status_count,
        "pending_count": len(pending),
    }
    return context
