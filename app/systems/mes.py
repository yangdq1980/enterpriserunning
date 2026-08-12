"""
MES 系统：设备 / 工单 / 设备事件。

**本文件承载本次重构最重要的一致性修复：`POST /work_orders/replace_planned`。**

原实现的排产落地流程是：
    for 每个旧 planned 工单: HTTP PATCH 置 cancelled + HTTP PATCH 订单回 pending
    for 每个新分配:          HTTP POST 建工单 + HTTP PATCH 订单置 scheduled

这个流程有三个严重问题：
1. **非原子**：任一步失败即留下「旧计划已取消、新计划未建立」的空窗，车间无单可做；
2. **非幂等**：重试会重复建单；
3. **N×2 次 HTTP 往返**：订单量上升后落地耗时线性膨胀，重排窗口被拉长。

现在收敛为一次调用：MES 在**单个数据库事务**内完成「取消旧 planned + 插入新 planned」，
并以 `idempotency_key` 去重，重复提交直接返回首次结果。
同时支持冻结窗口 `frozen_before`：即将开工的工单不被取消，避免抖动打断车间准备。
"""
from __future__ import annotations

from typing import Dict, List

from app import simclock
from app.catalog import MACHINE_STATUSES, MACHINES, WORK_ORDER_STATUSES
from app.config import get_settings
from app.db import get_database
from app.errors import NotFoundError, ValidationError
from app.http_util import Router
from app.logging_setup import get_logger
from app.migrations import table_is_empty

log = get_logger("mes")
DB_NAME = "mes"


def seed_if_empty() -> bool:
    if not get_settings().database.seed_on_empty:
        return False
    db = get_database(DB_NAME)
    if not table_is_empty(db, "machines"):
        return False
    now = simclock.now_abs()
    with db.transaction():
        db.executemany(
            "INSERT INTO machines(id, name, mtype, capacity_per_hour, status,"
            " available_from, updated_at) VALUES(?,?,?,?,'idle',?,?)",
            [(m[0], m[1], m[2], m[3], now, now) for m in MACHINES])
    log.info("MES 设备台账已灌入")
    return True


def build_router() -> Router:
    r = Router("mes")
    db = get_database(DB_NAME)

    @r.public_get(r"/health")
    def _health(p, d, q):
        return {"status": "ok", "system": "MES"}

    @r.public_get(r"/readyz")
    def _ready(p, d, q):
        db.ping()
        return {"status": "ready", "system": "MES"}

    # ---------------------------------------------------------- 设备
    @r.get(r"/machines")
    def _machines(p, d, q):
        return {"machines": db.query("SELECT * FROM machines ORDER BY id")}

    @r.patch(r"/machines/(?P<id>\d+)")
    def _patch_machine(p, d, q):
        machine_id = int(p["id"])
        row = db.query_one("SELECT * FROM machines WHERE id=?", (machine_id,))
        if not row:
            raise NotFoundError(f"设备不存在：{machine_id}")
        now = simclock.now_abs()
        with db.transaction():
            if "status" in d:
                status = str(d["status"])
                if status not in MACHINE_STATUSES:
                    raise ValidationError(
                        f"设备状态非法，可选：{'/'.join(MACHINE_STATUSES)}")
                db.execute("UPDATE machines SET status=?, updated_at=? WHERE id=?",
                           (status, now, machine_id))
            if "available_from" in d:
                db.execute(
                    "UPDATE machines SET available_from=?, updated_at=? WHERE id=?",
                    (float(d["available_from"]), now, machine_id))
        return {"updated": machine_id,
                "machine": db.query_one("SELECT * FROM machines WHERE id=?",
                                        (machine_id,))}

    @r.patch(r"/machines/batch")
    def _patch_machines_batch(p, d, q):
        items = d.get("items") or []
        if not isinstance(items, list):
            raise ValidationError("items 必须为数组")
        now = simclock.now_abs()
        updated = 0
        with db.transaction():
            for item in items:
                machine_id = int(item["machine_id"])
                sets, params = [], []
                if "status" in item:
                    if item["status"] not in MACHINE_STATUSES:
                        raise ValidationError(f"设备状态非法：{item['status']}")
                    sets.append("status=?")
                    params.append(item["status"])
                if "available_from" in item:
                    sets.append("available_from=?")
                    params.append(float(item["available_from"]))
                if not sets:
                    continue
                sets.append("updated_at=?")
                params.extend([now, machine_id])
                db.execute(f"UPDATE machines SET {', '.join(sets)} WHERE id=?", params)
                updated += 1
        return {"updated": updated}

    # ---------------------------------------------------------- 工单
    @r.get(r"/work_orders")
    def _work_orders(p, d, q):
        status = q.get("status")
        limit = min(int(q.get("limit", 5000)), 20000)
        if status:
            if status not in WORK_ORDER_STATUSES:
                raise ValidationError(
                    f"status 非法，可选：{'/'.join(WORK_ORDER_STATUSES)}")
            rows = db.query(
                "SELECT * FROM work_orders WHERE status=? ORDER BY start_min LIMIT ?",
                (status, limit))
        else:
            rows = db.query(
                "SELECT * FROM work_orders WHERE status != 'cancelled'"
                " ORDER BY start_min LIMIT ?", (limit,))
        return {"work_orders": rows}

    @r.post(r"/work_orders")
    def _create_work_order(p, d, q):
        required = ("order_id", "machine_id", "product_id", "qty",
                    "est_min", "start_min", "end_min")
        missing = [k for k in required if d.get(k) is None]
        if missing:
            raise ValidationError(f"缺少必填字段：{', '.join(missing)}")
        now = simclock.now_abs()
        with db.transaction():
            wo_id = db.execute(
                "INSERT INTO work_orders(order_id, machine_id, product_id, qty, est_min,"
                " start_min, end_min, status, plan_version, strategy, created_at,"
                " updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (int(d["order_id"]), int(d["machine_id"]), int(d["product_id"]),
                 int(d["qty"]), float(d["est_min"]), float(d["start_min"]),
                 float(d["end_min"]), str(d.get("status", "planned")),
                 int(d.get("plan_version", 0)), str(d.get("strategy") or ""), now, now))
        return {"work_order_id": wo_id, "created": True}

    @r.patch(r"/work_orders/(?P<id>\d+)")
    def _patch_work_order(p, d, q):
        wo_id = int(p["id"])
        row = db.query_one("SELECT * FROM work_orders WHERE id=?", (wo_id,))
        if not row:
            raise NotFoundError(f"工单不存在：{wo_id}")
        now = simclock.now_abs()
        with db.transaction():
            if "status" in d:
                status = str(d["status"])
                if status not in WORK_ORDER_STATUSES:
                    raise ValidationError(
                        f"工单状态非法，可选：{'/'.join(WORK_ORDER_STATUSES)}")
                db.execute("UPDATE work_orders SET status=?, updated_at=? WHERE id=?",
                           (status, now, wo_id))
        return {"updated": wo_id}

    @r.patch(r"/work_orders/batch_status")
    def _batch_status(p, d, q):
        items = d.get("items") or []
        if not isinstance(items, list):
            raise ValidationError("items 必须为数组")
        now = simclock.now_abs()
        updated = 0
        with db.transaction():
            for item in items:
                status = str(item["status"])
                if status not in WORK_ORDER_STATUSES:
                    raise ValidationError(f"工单状态非法：{status}")
                db.execute("UPDATE work_orders SET status=?, updated_at=? WHERE id=?",
                           (status, now, int(item["work_order_id"])))
                updated += 1
        return {"updated": updated}

    @r.post(r"/work_orders/replace_planned")
    def _replace_planned(p, d, q):
        """原子替换待开工计划。

        请求体：
          {
            "idempotency_key": "plan-42",      # 必填，通常为 plan_version 派生
            "plan_version": 42,
            "strategy": "EDD",
            "frozen_before": 1234.5,           # 可选：早于该时刻开工的工单不动
            "assignments": [ {order_id, machine_id, product_id, qty,
                              est_min, start_min, end_min}, ... ]
          }
        返回：cancelled / created 数量，以及被保留的冻结工单所属订单，
        供编排器同步 ERP 订单状态。
        """
        key = str(d.get("idempotency_key") or "").strip()
        if not key:
            raise ValidationError("idempotency_key 必填，用于保证重复提交幂等")
        assignments = d.get("assignments")
        if not isinstance(assignments, list):
            raise ValidationError("assignments 必须为数组")
        if len(assignments) > 5000:
            raise ValidationError("单次落地上限 5000 条工单")

        existing = db.query_one(
            "SELECT * FROM commit_log WHERE idempotency_key=?", (key,))
        if existing:
            return {"idempotent": True, "plan_version": existing["plan_version"],
                    "cancelled": existing["cancelled_count"],
                    "created": existing["created_count"],
                    "committed_at": existing["committed_at"],
                    "frozen_order_ids": [], "created_order_ids": []}

        plan_version = int(d.get("plan_version", 0))
        strategy = str(d.get("strategy") or "")
        frozen_before = d.get("frozen_before")
        frozen_before = float(frozen_before) if frozen_before is not None else None
        actor = str(d.get("actor") or "orchestrator")
        now = simclock.now_abs()

        with db.transaction():
            planned = db.query(
                "SELECT id, order_id, start_min FROM work_orders WHERE status='planned'")
            frozen_ids, cancel_ids = [], []
            for wo in planned:
                if frozen_before is not None and wo["start_min"] is not None \
                        and float(wo["start_min"]) <= frozen_before:
                    frozen_ids.append(wo["order_id"])
                else:
                    cancel_ids.append(wo["id"])

            for wo_id in cancel_ids:
                db.execute(
                    "UPDATE work_orders SET status='cancelled', updated_at=? WHERE id=?",
                    (now, wo_id))

            frozen_order_set = set(frozen_ids)
            created_order_ids = []
            for item in assignments:
                order_id = int(item["order_id"])
                if order_id in frozen_order_set:
                    continue    # 该订单的计划处于冻结窗口内，保持原样
                # 工单标准工时：列名 est_min；求解器产出 processing_min，真实系统适配
                # 器可能传 est_min，两者兼容，避免字段名不一致导致落地失败。
                est = item.get("est_min", item.get("processing_min", 0))
                db.execute(
                    "INSERT INTO work_orders(order_id, machine_id, product_id, qty,"
                    " est_min, start_min, end_min, status, plan_version, strategy,"
                    " created_at, updated_at) VALUES(?,?,?,?,?,?,?,'planned',?,?,?,?)",
                    (order_id, int(item["machine_id"]), int(item["product_id"]),
                     int(item["qty"]), float(est), float(item["start_min"]),
                     float(item["end_min"]), plan_version, strategy, now, now))
                created_order_ids.append(order_id)

            db.execute(
                "INSERT INTO commit_log(idempotency_key, plan_version, strategy,"
                " cancelled_count, created_count, committed_at, actor)"
                " VALUES(?,?,?,?,?,?,?)",
                (key, plan_version, strategy, len(cancel_ids),
                 len(created_order_ids), now, actor))

        log.info("排产计划已原子替换",
                 fields={"plan_version": plan_version, "strategy": strategy,
                         "cancelled": len(cancel_ids), "created": len(created_order_ids),
                         "frozen": len(frozen_order_set)})
        return {"idempotent": False, "plan_version": plan_version,
                "cancelled": len(cancel_ids), "created": len(created_order_ids),
                "frozen_order_ids": sorted(frozen_order_set),
                "created_order_ids": created_order_ids,
                "committed_at": now}

    # ---------------------------------------------------------- 事件
    @r.post(r"/events")
    def _create_event(p, d, q):
        if d.get("machine_id") is None or not d.get("event_type"):
            raise ValidationError("machine_id 与 event_type 必填")
        with db.transaction():
            event_id = db.execute(
                "INSERT INTO machine_events(machine_id, event_type, ts, note)"
                " VALUES(?,?,?,?)",
                (int(d["machine_id"]), str(d["event_type"]), simclock.now_abs(),
                 str(d.get("note") or "")[:500]))
        return {"event_id": event_id}

    @r.get(r"/events")
    def _events(p, d, q):
        limit = min(int(q.get("limit", 50)), 500)
        return {"events": db.query(
            "SELECT * FROM machine_events ORDER BY id DESC LIMIT ?", (limit,))}

    @r.get(r"/commit_log")
    def _commit_log(p, d, q):
        limit = min(int(q.get("limit", 50)), 500)
        return {"commits": db.query(
            "SELECT * FROM commit_log ORDER BY committed_at DESC LIMIT ?", (limit,))}

    @r.get(r"/snapshot")
    def _snapshot(p, d, q):
        return {
            "system": "MES",
            "machines": db.query("SELECT * FROM machines ORDER BY id"),
            "work_orders": db.query(
                "SELECT * FROM work_orders WHERE status != 'cancelled'"
                " ORDER BY start_min"),
            "events": db.query(
                "SELECT * FROM machine_events ORDER BY id DESC LIMIT 30"),
            "captured_at": simclock.now_abs(),
        }

    return r
