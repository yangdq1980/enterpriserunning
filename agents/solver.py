"""
求解 Agent：内置多种排产策略，针对同一批待排产订单生成多套候选方案，并各自计算 KPI。
策略：
  EDD      - 最早交货期优先
  SPT      - 最短加工时间优先（降低平均流程时间）
  PRIORITY - 订单优先级优先
  BALANCE  - 先进先出 + 最少负载设备分配（均衡产线负荷）
"""
import simclock


def _order(orders, strategy):
    if strategy == "EDD":
        return sorted(orders, key=lambda o: o["due_date"])
    if strategy == "SPT":
        return sorted(orders, key=lambda o: o["processing_minutes"])
    if strategy == "PRIORITY":
        return sorted(orders, key=lambda o: (-o["priority"], o["due_date"]))
    if strategy == "BALANCE":
        return sorted(orders, key=lambda o: o["created_at"])
    return list(orders)


def _schedule(orders, machines, inventory, strategy):
    # 候选设备：匹配类型且非维护/故障，初始空闲时间来自 MES
    free = {m["id"]: m["available_from"] for m in machines
            if m["status"] not in ("maintenance", "breakdown")}
    mtype = {m["id"]: m["mtype"] for m in machines}
    inv = dict(inventory)
    now = simclock.now_abs()

    assignments = []
    shortages = 0
    total_proc = 0
    for o in _order(orders, strategy):
        cands = [mid for mid in free if mtype.get(mid) == o["req_type"]]
        if not cands:
            cands = list(free.keys()) or [None]
        mid = min(cands, key=lambda x: free[x])
        start = max(free[mid], now)
        end = start + o["processing_minutes"]
        for (mat, need) in o["material_needs"]:
            have = inv.get(mat, 0)
            if have >= need:
                inv[mat] = have - need
            else:
                shortages += 1
                inv[mat] = max(0.0, have - need)
        assignments.append({
            "order_id": o["order_id"], "product_id": o["product_id"],
            "product_name": o["product_name"], "machine_id": mid,
            "start_min": round(start, 1), "end_min": round(end, 1),
            "processing_min": round(o["processing_minutes"], 1),
            "qty": o["qty"], "due_date": o["due_date"],
            "priority": o["priority"],
        })
        free[mid] = end
        total_proc += o["processing_minutes"]

    if assignments:
        starts = [a["start_min"] for a in assignments]
        ends = [a["end_min"] for a in assignments]
        makespan = max(ends) - min(starts)
        on_time = sum(1 for a in assignments if a["end_min"] <= a["due_date"])
        on_time_rate = on_time / len(assignments)
        active = len(set(a["machine_id"] for a in assignments))
        utilization = total_proc / (active * makespan) if makespan > 0 else 0
    else:
        makespan, on_time_rate, utilization = 0, 1.0, 0

    kpis = {
        "makespan": round(makespan, 1),
        "on_time_rate": round(on_time_rate, 3),
        "utilization": round(utilization, 3),
        "shortages": shortages,
        "orders": len(assignments),
    }
    # 加权评分：准时交付为主，兼顾利用率，惩罚缺料与长工期
    score = max(0.0, 100 * on_time_rate + 20 * utilization
                - 15 * shortages - 0.02 * makespan)
    return {"strategy": strategy, "assignments": assignments,
            "kpis": kpis, "score": round(score, 2)}


def solve(context):
    orders = context["pending_orders"]
    machines = context["machines"]
    inventory = context["inventory"]
    strategies = ["EDD", "SPT", "PRIORITY", "BALANCE"]
    plans = [_schedule(orders, machines, inventory, s) for s in strategies]
    return {"plans": plans, "order_count": len(orders)}
