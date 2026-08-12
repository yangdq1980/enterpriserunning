"""
ERP 系统：客户 / 产品 / BOM / 订单。

相较原实现的改进：
- 启动不再清库，改由 `app.migrations` 幂等迁移 + 仅空表时灌种子；
- 订单创建支持 `external_id` 幂等（企业系统重推同一张订单不会产生重复）；
- 入参严格校验（产品存在性、数量、优先级、交期），拒绝脏数据进入排产；
- 状态流转写入 `order_status_history`，满足审计追溯要求。
"""
from __future__ import annotations

import random
from typing import Dict, List

from app import simclock
from app.catalog import CUSTOMERS, ORDER_STATUSES, PRODUCTS
from app.config import get_settings
from app.db import get_database
from app.errors import ConflictError, NotFoundError, ValidationError
from app.http_util import Router
from app.logging_setup import get_logger
from app.migrations import table_is_empty
from app.security import PUBLIC

log = get_logger("erp")
DB_NAME = "erp"


# ---------------------------------------------------------------- 种子

def seed_if_empty() -> bool:
    settings = get_settings()
    if not settings.database.seed_on_empty:
        return False
    db = get_database(DB_NAME)
    if not table_is_empty(db, "products"):
        return False
    now = simclock.now_abs()
    with db.transaction():
        db.executemany(
            "INSERT INTO customers(id, name, code, created_at) VALUES(?,?,?,?)",
            [(c[0], c[1], c[2], now) for c in CUSTOMERS])
        db.executemany(
            "INSERT INTO products(id, sku, name, std_min_per_unit, req_type, active)"
            " VALUES(?,?,?,?,?,1)",
            [(p[0], p[1], p[2], p[3], p[4]) for p in PRODUCTS])
        db.executemany(
            "INSERT INTO bom(product_id, material_id, qty_per_unit) VALUES(?,?,?)",
            [(p[0], mid, qty) for p in PRODUCTS for (mid, qty) in p[5]])
        for _ in range(settings.simulation.initial_orders if settings.simulation.enabled else 0):
            _insert_order(db, _random_payload(), actor="seed")
    log.info("ERP 主数据与初始订单已灌入")
    return True


def _random_payload() -> dict:
    created = simclock.now_abs()
    return {
        "product_id": random.randint(1, len(PRODUCTS)),
        "qty": random.randint(50, 400),
        "customer_id": random.randint(1, len(CUSTOMERS)),
        "priority": random.choice([2, 3, 3, 4, 5]),
        "due_date": created + random.randint(200, 720),
        "note": "",
        "source": "simulator",
    }


# ---------------------------------------------------------------- 校验与写入

def _validate_order(db, payload: dict) -> dict:
    product_id = payload.get("product_id")
    if product_id is None:
        raise ValidationError("product_id 必填")
    try:
        product_id = int(product_id)
    except (TypeError, ValueError):
        raise ValidationError("product_id 必须为整数")
    product = db.query_one("SELECT * FROM products WHERE id=?", (product_id,))
    if not product:
        raise ValidationError(f"产品不存在：product_id={product_id}")
    if not product.get("active", 1):
        raise ValidationError(f"产品已停用：product_id={product_id}")

    try:
        qty = int(payload.get("qty") or 0)
    except (TypeError, ValueError):
        raise ValidationError("qty 必须为整数")
    if qty <= 0:
        raise ValidationError("qty 必须大于 0")
    if qty > 1_000_000:
        raise ValidationError("qty 超出单张订单上限（1,000,000）")

    priority = payload.get("priority", 3)
    try:
        priority = int(priority)
    except (TypeError, ValueError):
        raise ValidationError("priority 必须为整数")
    if not 1 <= priority <= 5:
        raise ValidationError("priority 取值范围为 1~5")

    now = simclock.now_abs()
    due_date = payload.get("due_date")
    if due_date in (None, ""):
        due_date = now + random.randint(200, 720)
    else:
        try:
            due_date = float(due_date)
        except (TypeError, ValueError):
            raise ValidationError("due_date 必须为数值（绝对分钟）")
        if due_date <= now:
            raise ValidationError("due_date 必须晚于当前时间")

    customer_id = payload.get("customer_id")
    if customer_id not in (None, ""):
        customer_id = int(customer_id)
        if not db.query_one("SELECT id FROM customers WHERE id=?", (customer_id,)):
            raise ValidationError(f"客户不存在：customer_id={customer_id}")
    else:
        customer_id = random.randint(1, len(CUSTOMERS))

    return {
        "product_id": product_id,
        "qty": qty,
        "priority": priority,
        "due_date": due_date,
        "customer_id": customer_id,
        "note": str(payload.get("note") or "")[:500],
        "source": str(payload.get("source") or "api")[:50],
        "external_id": (str(payload["external_id"])[:100]
                        if payload.get("external_id") else None),
    }


def _insert_order(db, payload: dict, *, actor: str = "api") -> Dict:
    data = _validate_order(db, payload)
    if data["external_id"]:
        existing = db.query_one("SELECT * FROM orders WHERE external_id=?",
                                (data["external_id"],))
        if existing:
            # 幂等：同一外部单号重复推送直接返回已有订单
            return {"order": existing, "created": False, "idempotent": True}
    now = simclock.now_abs()
    order_id = db.execute(
        "INSERT INTO orders(customer_id, product_id, qty, due_date, priority, status,"
        " created_at, updated_at, note, source, external_id)"
        " VALUES(?,?,?,?,?,'pending',?,?,?,?,?)",
        (data["customer_id"], data["product_id"], data["qty"], data["due_date"],
         data["priority"], now, now, data["note"], data["source"], data["external_id"]))
    db.execute(
        "INSERT INTO order_status_history(order_id, from_status, to_status, changed_at,"
        " actor, reason) VALUES(?,?,?,?,?,?)",
        (order_id, None, "pending", now, actor, "订单创建"))
    row = db.query_one("SELECT * FROM orders WHERE id=?", (order_id,))
    return {"order": row, "created": True, "idempotent": False}


# ---------------------------------------------------------------- 路由

def build_router() -> Router:
    r = Router("erp")
    db = get_database(DB_NAME)

    @r.public_get(r"/health")
    def _health(p, d, q):
        return {"status": "ok", "system": "ERP"}

    @r.public_get(r"/readyz")
    def _ready(p, d, q):
        db.ping()
        return {"status": "ready", "system": "ERP"}

    @r.get(r"/products")
    def _products(p, d, q):
        return {"products": db.query("SELECT * FROM products ORDER BY id")}

    @r.get(r"/customers")
    def _customers(p, d, q):
        return {"customers": db.query("SELECT * FROM customers ORDER BY id")}

    @r.get(r"/bom")
    def _bom(p, d, q):
        return {"bom": db.query("SELECT * FROM bom ORDER BY product_id, material_id")}

    @r.get(r"/orders")
    def _orders(p, d, q):
        status = q.get("status")
        limit = min(int(q.get("limit", 2000)), 10000)
        if status:
            if status not in ORDER_STATUSES:
                raise ValidationError(f"status 非法，可选：{'/'.join(ORDER_STATUSES)}")
            rows = db.query(
                "SELECT * FROM orders WHERE status=? ORDER BY created_at LIMIT ?",
                (status, limit))
        else:
            rows = db.query(
                "SELECT * FROM orders ORDER BY created_at DESC LIMIT ?", (limit,))
        return {"orders": rows, "count": len(rows)}

    @r.get(r"/orders/(?P<id>\d+)")
    def _order_detail(p, d, q):
        row = db.query_one("SELECT * FROM orders WHERE id=?", (int(p["id"]),))
        if not row:
            raise NotFoundError(f"订单不存在：{p['id']}")
        history = db.query(
            "SELECT * FROM order_status_history WHERE order_id=? ORDER BY id",
            (int(p["id"]),))
        return {"order": row, "history": history}

    @r.post(r"/orders")
    def _create_order(p, d, q):
        with db.transaction():
            return _insert_order(db, d)

    @r.patch(r"/orders/(?P<id>\d+)")
    def _patch_order(p, d, q):
        order_id = int(p["id"])
        row = db.query_one("SELECT * FROM orders WHERE id=?", (order_id,))
        if not row:
            raise NotFoundError(f"订单不存在：{order_id}")
        now = simclock.now_abs()
        with db.transaction():
            if "status" in d:
                new_status = str(d["status"])
                if new_status not in ORDER_STATUSES:
                    raise ValidationError(
                        f"status 非法，可选：{'/'.join(ORDER_STATUSES)}")
                if row["status"] != new_status:
                    db.execute(
                        "UPDATE orders SET status=?, updated_at=? WHERE id=?",
                        (new_status, now, order_id))
                    db.execute(
                        "INSERT INTO order_status_history(order_id, from_status,"
                        " to_status, changed_at, actor, reason) VALUES(?,?,?,?,?,?)",
                        (order_id, row["status"], new_status, now,
                         str(d.get("actor") or "api"), str(d.get("reason") or "")))
            if "note" in d:
                db.execute("UPDATE orders SET note=?, updated_at=? WHERE id=?",
                           (str(d["note"])[:500], now, order_id))
            if "priority" in d:
                priority = int(d["priority"])
                if not 1 <= priority <= 5:
                    raise ValidationError("priority 取值范围为 1~5")
                db.execute("UPDATE orders SET priority=?, updated_at=? WHERE id=?",
                           (priority, now, order_id))
        return {"updated": order_id,
                "order": db.query_one("SELECT * FROM orders WHERE id=?", (order_id,))}

    @r.patch(r"/orders/batch_status")
    def _batch_status(p, d, q):
        """批量改状态，用于编排器落地时减少 HTTP 往返（原实现每单一次调用）。"""
        items = d.get("items") or []
        if not isinstance(items, list) or not items:
            raise ValidationError("items 必须为非空数组")
        if len(items) > 2000:
            raise ValidationError("单次批量上限 2000 条")
        now = simclock.now_abs()
        updated = 0
        with db.transaction():
            for item in items:
                order_id = int(item["order_id"])
                new_status = str(item["status"])
                if new_status not in ORDER_STATUSES:
                    raise ValidationError(f"status 非法：{new_status}")
                row = db.query_one("SELECT status FROM orders WHERE id=?", (order_id,))
                if not row or row["status"] == new_status:
                    continue
                db.execute("UPDATE orders SET status=?, updated_at=? WHERE id=?",
                           (new_status, now, order_id))
                db.execute(
                    "INSERT INTO order_status_history(order_id, from_status, to_status,"
                    " changed_at, actor, reason) VALUES(?,?,?,?,?,?)",
                    (order_id, row["status"], new_status, now,
                     str(d.get("actor") or "orchestrator"),
                     str(d.get("reason") or "排产落地")))
                updated += 1
        return {"updated": updated}

    @r.get(r"/snapshot")
    def _snapshot(p, d, q):
        return {
            "system": "ERP",
            "products": db.query("SELECT * FROM products ORDER BY id"),
            "bom": db.query("SELECT * FROM bom"),
            "customers": db.query("SELECT * FROM customers ORDER BY id"),
            "orders": db.query(
                "SELECT * FROM orders WHERE status IN ('pending','scheduled',"
                "'in_production') OR created_at > ? ORDER BY id",
                (simclock.now_abs() - 4320,)),
            "captured_at": simclock.now_abs(),
        }

    return r
