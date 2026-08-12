"""
编排 Agent（中枢）。

把采集→汇总→求解→审核串成闭环，并把选定方案**安全地**落地到 MES/ERP/WMS。

本次重构修复的三处会阻断生产的缺陷：
1. **上游故障不再清空计划**：aggregate() 抛 UpstreamError 时，本轮直接跳过，
   保持既有计划不变，并暴露 orchestrator_up=0 供告警，而不是拿空数据去撤单。
2. **数据质量门禁**：数据完整性低于阈值时跳过落地（原实现无此概念）。
3. **原子 + 幂等落地**：调用 MES 的 replace_planned 单次完成「取消旧+建新」，
   幂等键由 plan_version 派生，重排风暴或重试都不会产生重复/空窗工单。

另外引入排产版本号、冻结窗口、方案持久化（plan_versions 表），
以及 reschedule 去抖动（合并短时间内的多次触发）。
"""
from __future__ import annotations

import json
import threading
import time
from typing import Dict, Optional

from app import eventlog, metrics, simclock
from app.adapters import get_adapters
from app.adapters.base import AggregatedContext
from app.agents.aggregator import aggregate
from app.agents.audit import decide
from app.agents.solver import solve
from app.config import get_settings
from app.db import get_database
from app.errors import UpstreamError
from app.logging_setup import get_logger

log = get_logger("orchestrator")


class Orchestrator:
    def __init__(self):
        self.decision: Optional[dict] = None
        self.state: Dict = {}
        self.last_signature = None
        self.plan_version = 0
        self.lock = threading.RLock()
        self.reschedule_event = threading.Event()
        self.running = threading.Event()
        self.running.set()
        self.healthy = False
        self._load_last_version()

    # ------------------------------------------------------------ 版本
    def _load_last_version(self) -> None:
        try:
            db = get_database("platform")
            row = db.query_one("SELECT MAX(version) AS v FROM plan_versions")
            if row and row["v"]:
                self.plan_version = int(row["v"])
                log.info("恢复排产版本号", fields={"plan_version": self.plan_version})
        except Exception as exc:
            log.debug("排产版本号加载跳过", fields={"error": str(exc)})

    # ------------------------------------------------------------ 签名
    @staticmethod
    def _signature(ctx: AggregatedContext):
        pending = tuple(sorted(o["order_id"] for o in ctx.pending_orders))
        machines = tuple(sorted((int(m["id"]), m["status"]) for m in ctx.machines))
        return pending, machines

    # ------------------------------------------------------------ 落地
    def _commit(self, decision: dict, ctx: AggregatedContext) -> None:
        chosen = decision.get("chosen_plan")
        if not chosen:
            return
        adapters = get_adapters()
        cfg = get_settings().scheduling
        self.plan_version += 1
        version = self.plan_version
        strategy = chosen["strategy"]
        assignments = chosen["assignments"]
        frozen_before = ctx.now + cfg.frozen_window_min

        # 1) 原子替换 MES 计划工单（单次调用，幂等）
        result = adapters.mes.replace_planned({
            "idempotency_key": f"plan-{version}",
            "plan_version": version,
            "strategy": strategy,
            "frozen_before": frozen_before,
            "assignments": assignments,
            "actor": "orchestrator",
        })

        # 2) 回写 ERP 订单状态（批量单事务）
        created_ids = set(result.get("created_order_ids", []))
        frozen_ids = set(result.get("frozen_order_ids", []))
        # 被本轮撤销、但不在新计划中的订单回退 pending；新排入的置 scheduled
        prev_scheduled = {int(o["id"]) for o in ctx.orders
                          if o.get("status") == "scheduled"}
        to_scheduled = [{"order_id": oid, "status": "scheduled"}
                        for oid in created_ids]
        to_pending = [{"order_id": oid, "status": "pending"}
                      for oid in (prev_scheduled - created_ids - frozen_ids)]
        if to_scheduled:
            adapters.erp.batch_update_order_status(
                to_scheduled, actor="orchestrator", reason=f"排产落地 v{version}")
        if to_pending:
            adapters.erp.batch_update_order_status(
                to_pending, actor="orchestrator", reason=f"重排回退 v{version}")

        # 3) 持久化方案版本，供审计与回溯
        self._persist_plan(version, chosen, decision, ctx)

        metrics.schedule_commits_total.inc(strategy=strategy)
        metrics.last_success_timestamp.set(time.time())
        eventlog.push(
            "schedule",
            f"排产落地 v{version}：采用【{strategy}】方案，新建 {result.get('created', 0)} 单，"
            f"撤销 {result.get('cancelled', 0)} 单，冻结保留 {len(frozen_ids)} 单",
            {"plan_version": version, "strategy": strategy})

    def _persist_plan(self, version: int, chosen: dict, decision: dict,
                      ctx: AggregatedContext) -> None:
        try:
            db = get_database("platform")
            k = chosen["kpis"]
            db.execute(
                "INSERT INTO plan_versions(version, strategy, score, on_time_rate,"
                " utilization, shortages, makespan, order_count, rationale,"
                " candidates_json, assignments_json, created_at, sim_now)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (version, chosen["strategy"], chosen["score"], k["on_time_rate"],
                 k["utilization"], k["shortages"], k["makespan"], k["orders"],
                 decision["rationale"],
                 json.dumps(decision["candidates"], ensure_ascii=False),
                 json.dumps(chosen["assignments"], ensure_ascii=False),
                 time.time(), ctx.now))
        except Exception as exc:
            log.warning("方案持久化失败（不影响落地）", fields={"error": str(exc)})

    def _resolve(self, ctx: AggregatedContext) -> None:
        metrics.schedule_runs_total.inc()
        with metrics.schedule_duration_seconds.time():
            result = solve(ctx)
            decision = decide(result)
        self._commit(decision, ctx)
        with self.lock:
            self.decision = decision
            self.last_signature = self._signature(ctx)

    # ------------------------------------------------------------ 看板状态
    def _build_state(self, ctx: AggregatedContext) -> dict:
        wos = [w for w in ctx.work_orders if w["status"] != "cancelled"]
        with self.lock:
            decision = self.decision
        live = [w for w in wos if w["status"] in ("planned", "running")]
        schedule_kpis = None
        if live:
            starts = [w["start_min"] for w in live if w.get("start_min") is not None]
            ends = [w["end_min"] for w in live if w.get("end_min") is not None]
            if starts and ends:
                makespan = max(ends) - min(starts)
                due_map = {int(o["id"]): o.get("due_date", 1e18) for o in ctx.orders}
                on_time = sum(1 for w in live
                              if w["end_min"] <= due_map.get(w["order_id"], 1e18))
                total_proc = sum(w.get("est_min", 0) for w in live)
                active = len(set(w["machine_id"] for w in live))
                utilization = total_proc / (active * makespan) if makespan > 0 else 0.0
                shortages = (decision["chosen_plan"]["kpis"]["shortages"]
                             if decision and decision.get("chosen_plan") else 0)
                schedule_kpis = {
                    "makespan": round(makespan, 1),
                    "on_time_rate": round(on_time / len(live), 3),
                    "utilization": round(min(utilization, 1.0), 3),
                    "shortages": shortages,
                    "orders": len(live),
                }
                metrics.plan_on_time_rate.set(schedule_kpis["on_time_rate"])
                metrics.plan_utilization.set(schedule_kpis["utilization"])
                metrics.plan_shortages.set(schedule_kpis["shortages"])

        # 设备状态指标
        status_counter: Dict[str, int] = {}
        for m in ctx.machines:
            status_counter[m["status"]] = status_counter.get(m["status"], 0) + 1
        for status, count in status_counter.items():
            metrics.machines_by_status.set(count, status=status)
        metrics.pending_orders.set(ctx.pending_count)

        state = {
            "sim_now": ctx.now,
            "sim_now_str": simclock.fmt(ctx.now),
            "clock": simclock.get_clock().describe(),
            "plan_version": self.plan_version,
            "machines": ctx.machines,
            "orders": ctx.orders,
            "work_orders": wos,
            "inventory": [{"material_id": k, "qty": v}
                          for k, v in ctx.inventory.items()],
            "order_status_count": ctx.order_status_count,
            "pending_count": ctx.pending_count,
            "products": ctx.products,
            "decision": decision,
            "schedule_kpis": schedule_kpis,
            "data_quality": ctx.data_quality,
            "quality_issues": ctx.quality_issues,
            "healthy": self.healthy,
            "events": eventlog.recent(50),
            "updated_at": time.time(),
        }
        return state

    # ------------------------------------------------------------ 主循环
    def loop(self) -> None:
        log.info("编排循环启动")
        cfg = get_settings().scheduling
        while self.running.is_set():
            try:
                ctx = aggregate()
                self.healthy = True
                metrics.orchestrator_up.set(1)

                # 数据质量门禁：残缺数据不得覆盖在执行的计划
                if ctx.data_quality < cfg.min_data_quality:
                    metrics.schedule_skipped_total.inc(reason="low_quality")
                    log.warning("数据质量低于阈值，跳过本轮落地",
                                fields={"quality": ctx.data_quality,
                                        "threshold": cfg.min_data_quality,
                                        "issues": ctx.quality_issues})
                    eventlog.push("warn",
                                  f"数据质量 {ctx.data_quality} 低于阈值 "
                                  f"{cfg.min_data_quality}，本轮暂不重排",
                                  {"issues": ctx.quality_issues})
                    self.state = self._build_state(ctx)
                else:
                    signature = self._signature(ctx)
                    with self.lock:
                        need = (self.last_signature is None
                                or signature != self.last_signature)
                    if need and ctx.pending_orders:
                        self._resolve(ctx)
                    elif need:
                        # 无待排订单：仅更新签名，绝不触发落地（避免清空在产计划）
                        with self.lock:
                            self.last_signature = signature
                    self.state = self._build_state(ctx)

            except UpstreamError as exc:
                self.healthy = False
                metrics.orchestrator_up.set(0)
                metrics.schedule_skipped_total.inc(reason="upstream_error")
                log.error("上游不可用，跳过本轮（保持既有计划不变）",
                          fields={"error": exc.message, "detail": exc.detail})
                eventlog.push("error",
                              f"上游系统不可用，已跳过本轮排产：{exc.message}")
            except Exception as exc:
                self.healthy = False
                metrics.orchestrator_up.set(0)
                log.error("编排循环异常", exc_info=True)
                eventlog.push("error", f"编排器异常：{exc}")

            self.reschedule_event.wait(cfg.loop_interval_s)
            self.reschedule_event.clear()

    def stop(self) -> None:
        self.running.clear()
        self.reschedule_event.set()

    # ------------------------------------------------------------ 外部操作
    def insert_order(self, payload: dict) -> dict:
        resp = get_adapters().erp.create_order(payload)
        order = resp.get("order")
        if order:
            eventlog.push(
                "order",
                f"插单：#{order.get('id')} 产品{order.get('product_id')} "
                f"×{order.get('qty')} 优先级{order.get('priority', '-')}",
                {"order_id": order.get("id")})
            self.reschedule_event.set()
        return resp

    def force_reschedule(self) -> dict:
        with self.lock:
            self.last_signature = None  # 强制下一轮重算
        self.reschedule_event.set()
        eventlog.push("schedule", "收到强制重排指令")
        return {"ok": True, "plan_version": self.plan_version}

    def health(self) -> dict:
        return {"healthy": self.healthy, "plan_version": self.plan_version,
                "running": self.running.is_set(),
                "state_age_s": round(time.time() - self.state.get("updated_at", 0), 1)
                if self.state else None}


ORCH = Orchestrator()
