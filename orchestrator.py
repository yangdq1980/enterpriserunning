"""
编排 Agent（中枢）：循环驱动 采集→汇总→求解→审核，并把最终方案落地到 MES/ERP。
- 锁定在产工单（running/done 不重排），仅对待排产订单重排，支持插单/新单触发的重排。
- 对外提供看板数据接口 /api/state 与插单接口 /api/orders。
"""
import threading
import time
from config import ERP_URL, MES_URL, ORCH_PORT
import simclock
import api
import eventlog
from agents.aggregator import aggregate
from agents.solver import solve
from agents.audit import decide


class Orchestrator:
    def __init__(self):
        self.decision = None
        self.state = {}
        self.last_sig = None
        self.lock = threading.Lock()
        self.reschedule_event = threading.Event()

    # ---- 签名：仅由待排产订单集合与设备状态变化触发重排 ----
    def _signature(self, ctx):
        pending = tuple(sorted(o["order_id"] for o in ctx["pending_orders"]))
        machines = tuple(sorted((m["id"], m["status"]) for m in ctx["machines"]))
        return (pending, machines)

    def _commit(self, decision, ctx):
        chosen = decision.get("chosen_plan")
        if not chosen:
            return
        assignments = chosen["assignments"]
        # 1) 旧 planned 工单撤销，对应订单回退 pending
        planned = api.get(f"{MES_URL}/work_orders?status=planned").get("work_orders", [])
        for wo in planned:
            api.patch(f"{ERP_URL}/orders/{wo['order_id']}", {"status": "pending"})
            api.patch(f"{MES_URL}/work_orders/{wo['id']}", {"status": "cancelled"})
        # 2) 按选定方案创建 planned 工单并标记订单 scheduled
        for a in assignments:
            api.post(f"{MES_URL}/work_orders", {
                "order_id": a["order_id"], "machine_id": a["machine_id"],
                "product_id": a["product_id"], "qty": a["qty"],
                "est_min": a["processing_min"], "start_min": a["start_min"],
                "end_min": a["end_min"], "status": "planned"})
            api.patch(f"{ERP_URL}/orders/{a['order_id']}", {"status": "scheduled"})
        eventlog.push("schedule",
                      f"排产完成：采用【{chosen['strategy']}】方案，共{len(assignments)}个工单",
                      {"strategy": chosen["strategy"]})

    def _resolve(self, ctx):
        res = solve(ctx)
        decision = decide(res)
        self._commit(decision, ctx)
        with self.lock:
            self.decision = decision
            self.last_sig = self._signature(ctx)

    def _build_state(self, ctx):
        now = ctx["now"]
        wos = [w for w in ctx["work_orders"] if w["status"] != "cancelled"]
        with self.lock:
            decision = self.decision
        # 基于“已排程+在产”工单计算实时排产 KPI（比仅对待排产订单的 KPI 更有意义）
        live = [w for w in wos if w["status"] in ("planned", "running")]
        schedule_kpis = None
        if live:
            start_min = min(w["start_min"] for w in live)
            end_min = max(w["end_min"] for w in live)
            makespan = end_min - start_min
            due_map = {o["id"]: o["due_date"] for o in ctx.get("orders", [])}
            on_time = sum(1 for w in live if w["end_min"] <= due_map.get(w["order_id"], 1e18))
            on_time_rate = on_time / len(live)
            total_proc = sum(w["est_min"] for w in live)
            active = len(set(w["machine_id"] for w in live))
            utilization = total_proc / (active * makespan) if makespan > 0 else 0
            schedule_kpis = {
                "makespan": round(makespan, 1),
                "on_time_rate": round(on_time_rate, 3),
                "utilization": round(utilization, 3),
                "shortages": decision["chosen_plan"]["kpis"]["shortages"] if decision else 0,
                "orders": len(live),
            }
        state = {
            "sim_now": now,
            "sim_now_str": simclock.fmt(now),
            "machines": ctx["machines"],
            "orders": ctx["orders"] if "orders" in ctx else [],
            "work_orders": wos,
            "inventory": [{"material_id": k, "qty": v}
                          for k, v in ctx["inventory"].items()],
            "order_status_count": ctx["order_status_count"],
            "pending_count": ctx["pending_count"],
            "products": ctx["products"],
            "decision": decision,
            "schedule_kpis": schedule_kpis,
            "events": eventlog.recent(50),
        }
        return state

    def loop(self):
        print("[orchestrator] started")
        while True:
            try:
                ctx = aggregate()
                # 兼容 aggregate 返回里没有单独 orders 列表时的补齐
                if "orders" not in ctx:
                    ctx["orders"] = []
                sig = self._signature(ctx)
                with self.lock:
                    need = (self.last_sig is None) or (sig != self.last_sig)
                if need:
                    if ctx["pending_orders"]:
                        self._resolve(ctx)
                    else:
                        # 无待排产订单时不重排，避免误删已提交(planned)的工单
                        with self.lock:
                            self.last_sig = self._signature(ctx)
                # 刷新看板状态（即使未重排也更新设备/工单动态）
                self.state = self._build_state(ctx)
            except Exception as e:
                eventlog.push("error", f"orchestrator异常: {e}")
            # 等待重排事件或超时
            self.reschedule_event.wait(3)
            self.reschedule_event.clear()

    def insert_order(self, payload):
        """插单 / 新单：写入 ERP 并触发即时重排。"""
        resp = api.post(f"{ERP_URL}/orders", payload)
        if "order" in resp:
            o = resp["order"]
            eventlog.push("order", f"插单（手动）：#{o['id']} 产品{o['product_id']} ×{o['qty']} 优先级{o.get('priority','-')}",
                          {"order_id": o["id"]})
            self.reschedule_event.set()
        return resp

    def force_reschedule(self):
        self.reschedule_event.set()
        return {"ok": True}


# 单例
ORCH = Orchestrator()
