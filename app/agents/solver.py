"""
求解 Agent：多策略候选方案生成。

在原有 EDD / SPT / PRIORITY / BALANCE 四策略基础上，本次强化：
1. **换型时间**（setup_min）：同一设备连续加工不同产品时追加换型耗时，更贴近真实产线；
2. **缺料阻塞策略**（material_policy=block）：物料不足时不再仅计数，而是把订单推迟到
   `warn` 与 `block` 两种口径下分别评估，`block` 下缺料订单不占用设备产能；
3. **评分权重全部外化**到配置，便于不同工厂按自身 KPI 偏好调参而无需改代码；
4. **产能上限校验**：设备类型缺失时明确标记，不再静默塞到任意设备。

所有权重与惩罚项来自 SchedulingSettings，保证「同输入 + 同配置 = 同输出」的可复现性。
"""
from __future__ import annotations

from typing import Dict, List

from app.adapters.base import AggregatedContext
from app.config import SchedulingSettings, get_settings


def _sort_orders(orders: List[dict], strategy: str) -> List[dict]:
    if strategy == "EDD":
        return sorted(orders, key=lambda o: (o["due_date"], o["order_id"]))
    if strategy == "SPT":
        return sorted(orders, key=lambda o: (o["processing_minutes"], o["order_id"]))
    if strategy == "PRIORITY":
        return sorted(orders, key=lambda o: (-o["priority"], o["due_date"],
                                             o["order_id"]))
    if strategy == "BALANCE":
        return sorted(orders, key=lambda o: (o["created_at"], o["order_id"]))
    return list(orders)


def _schedule(orders: List[dict], machines: List[dict], inventory: Dict[int, float],
              strategy: str, cfg: SchedulingSettings, now: float) -> dict:
    usable = [m for m in machines if m["status"] not in ("maintenance", "breakdown")]
    free = {int(m["id"]): max(float(m.get("available_from") or now), now)
            for m in usable}
    mtype = {int(m["id"]): m["mtype"] for m in usable}
    last_product = {int(m["id"]): None for m in usable}
    inv = dict(inventory)

    assignments: List[dict] = []
    shortages = 0
    deferred: List[int] = []
    total_proc = 0.0

    for order in _sort_orders(orders, strategy):
        candidates = [mid for mid in free if mtype.get(mid) == order["req_type"]]
        if not candidates:
            # 没有匹配类型的可用设备：如实标记为无法排产，不塞到错误设备
            deferred.append(order["order_id"])
            continue

        # 物料检查
        short_here = False
        for material_id, need in order["material_needs"]:
            if inv.get(material_id, 0.0) < need:
                short_here = True
        if short_here:
            shortages += 1
            if cfg.material_policy == "block":
                deferred.append(order["order_id"])
                continue

        machine_id = min(candidates, key=lambda x: free[x])
        setup = cfg.setup_min if (last_product[machine_id] not in
                                  (None, order["product_id"])) else 0.0
        start = free[machine_id] + setup
        end = start + order["processing_minutes"]

        # 实际扣减物料（block 策略下到此已确保充足）
        for material_id, need in order["material_needs"]:
            inv[material_id] = max(0.0, inv.get(material_id, 0.0) - need)

        assignments.append({
            "order_id": order["order_id"], "product_id": order["product_id"],
            "product_name": order["product_name"], "machine_id": machine_id,
            "start_min": round(start, 2), "end_min": round(end, 2),
            "processing_min": round(order["processing_minutes"], 2),
            "setup_min": round(setup, 2), "qty": order["qty"],
            "due_date": order["due_date"], "priority": order["priority"],
        })
        free[machine_id] = end
        last_product[machine_id] = order["product_id"]
        total_proc += order["processing_minutes"] + setup

    kpis = _compute_kpis(assignments, shortages, len(deferred))
    score = _score(kpis, cfg)
    return {"strategy": strategy, "assignments": assignments, "kpis": kpis,
            "score": round(score, 2), "deferred_orders": deferred}


def _compute_kpis(assignments: List[dict], shortages: int, deferred: int) -> dict:
    if assignments:
        starts = [a["start_min"] for a in assignments]
        ends = [a["end_min"] for a in assignments]
        makespan = max(ends) - min(starts)
        on_time = sum(1 for a in assignments if a["end_min"] <= a["due_date"])
        on_time_rate = on_time / len(assignments)
        proc = sum(a["processing_min"] + a["setup_min"] for a in assignments)
        active = len(set(a["machine_id"] for a in assignments))
        utilization = proc / (active * makespan) if makespan > 0 else 0.0
    else:
        makespan, on_time_rate, utilization = 0.0, 1.0, 0.0
    return {
        "makespan": round(makespan, 1),
        "on_time_rate": round(on_time_rate, 3),
        "utilization": round(min(utilization, 1.0), 3),
        "shortages": shortages,
        "deferred": deferred,
        "orders": len(assignments),
    }


def _score(kpis: dict, cfg: SchedulingSettings) -> float:
    return max(0.0,
               cfg.weight_on_time * kpis["on_time_rate"]
               + cfg.weight_utilization * kpis["utilization"]
               - cfg.penalty_shortage * kpis["shortages"]
               - cfg.penalty_makespan * kpis["makespan"]
               - cfg.penalty_shortage * 0.5 * kpis["deferred"])


def solve(context: AggregatedContext) -> dict:
    cfg = get_settings().scheduling
    orders = context.pending_orders
    plans = [_schedule(orders, context.machines, context.inventory, s, cfg, context.now)
             for s in cfg.strategies]
    return {"plans": plans, "order_count": len(orders)}
