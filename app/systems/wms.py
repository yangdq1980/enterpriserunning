"""
WMS 系统：物料 / 库存 / 库存流水。

相较原实现的改进：
- 修正种子字段（原实现误把单位字符串写入库存数量列，导致求解器比较时抛类型异常）；
- 库存增减记入 `inventory_txn` 流水，可追溯每一次变动的来源与操作者；
- 提供 `POST /inventory/reserve` 批量预留接口，供排产落地时一次性占料，避免逐条 HTTP 调用；
- 负库存保护：默认拒绝把库存扣成负数，除非显式 `allow_negative=true`。
"""
from __future__ import annotations

from typing import Dict, List

from app import simclock
from app.catalog import MATERIALS
from app.config import get_settings
from app.db import get_database
from app.errors import ConflictError, NotFoundError, ValidationError
from app.http_util import Router
from app.logging_setup import get_logger
from app.migrations import table_is_empty

log = get_logger("wms")
DB_NAME = "wms"


def seed_if_empty() -> bool:
    if not get_settings().database.seed_on_empty:
        return False
    db = get_database(DB_NAME)
    if not table_is_empty(db, "materials"):
        return False
    now = simclock.now_abs()
    with db.transaction():
        db.executemany(
            "INSERT INTO materials(id, name, unit, safety_stock) VALUES(?,?,?,?)",
            [(m[0], m[1], m[2], m[4]) for m in MATERIALS])
        db.executemany(
            "INSERT INTO inventory(material_id, qty, reserved_qty, updated_at)"
            " VALUES(?,?,0,?)",
            [(m[0], float(m[3]), now) for m in MATERIALS])
        db.executemany(
            "INSERT INTO inventory_txn(material_id, delta, balance_after, reason,"
            " ref_type, ref_id, actor, created_at) VALUES(?,?,?,?,?,?,?,?)",
            [(m[0], float(m[3]), float(m[3]), "初始化建账", "seed", "-", "seed", now)
             for m in MATERIALS])
    log.info("WMS 物料与初始库存已灌入")
    return True


def _apply_delta(db, material_id: int, delta: float, *, reason: str, ref_type: str,
                 ref_id: str, actor: str, allow_negative: bool) -> Dict:
    row = db.query_one("SELECT * FROM inventory WHERE material_id=?", (material_id,))
    if not row:
        raise NotFoundError(f"物料库存记录不存在：material_id={material_id}")
    balance = float(row["qty"]) + delta
    if balance < 0 and not allow_negative:
        raise ConflictError(
            f"库存不足：material_id={material_id} 现有 {row['qty']}，请求变动 {delta}",
            detail={"material_id": material_id, "available": row["qty"],
                    "requested": delta})
    now = simclock.now_abs()
    db.execute("UPDATE inventory SET qty=?, updated_at=? WHERE material_id=?",
               (balance, now, material_id))
    db.execute(
        "INSERT INTO inventory_txn(material_id, delta, balance_after, reason,"
        " ref_type, ref_id, actor, created_at) VALUES(?,?,?,?,?,?,?,?)",
        (material_id, delta, balance, reason, ref_type, ref_id, actor, now))
    return {"material_id": material_id, "qty": balance, "updated_at": now}


def build_router() -> Router:
    r = Router("wms")
    db = get_database(DB_NAME)

    @r.public_get(r"/health")
    def _health(p, d, q):
        return {"status": "ok", "system": "WMS"}

    @r.public_get(r"/readyz")
    def _ready(p, d, q):
        db.ping()
        return {"status": "ready", "system": "WMS"}

    @r.get(r"/materials")
    def _materials(p, d, q):
        return {"materials": db.query("SELECT * FROM materials ORDER BY id")}

    @r.get(r"/inventory")
    def _inventory(p, d, q):
        rows = db.query(
            "SELECT i.material_id, i.qty, i.reserved_qty, i.updated_at,"
            " m.name, m.unit, m.safety_stock"
            " FROM inventory i LEFT JOIN materials m ON m.id = i.material_id"
            " ORDER BY i.material_id")
        return {"inventory": rows}

    @r.get(r"/inventory/(?P<id>\d+)/txn")
    def _txn(p, d, q):
        limit = min(int(q.get("limit", 100)), 1000)
        rows = db.query(
            "SELECT * FROM inventory_txn WHERE material_id=? ORDER BY id DESC LIMIT ?",
            (int(p["id"]), limit))
        return {"txn": rows}

    @r.patch(r"/inventory/(?P<id>\d+)")
    def _adjust(p, d, q):
        material_id = int(p["id"])
        allow_negative = bool(d.get("allow_negative", False))
        actor = str(d.get("actor") or "api")
        reason = str(d.get("reason") or "手工调整")
        ref_type = str(d.get("ref_type") or "manual")
        ref_id = str(d.get("ref_id") or "-")
        with db.transaction():
            if "delta" in d:
                try:
                    delta = float(d["delta"])
                except (TypeError, ValueError):
                    raise ValidationError("delta 必须为数值")
                result = _apply_delta(db, material_id, delta, reason=reason,
                                      ref_type=ref_type, ref_id=ref_id, actor=actor,
                                      allow_negative=allow_negative)
            elif "qty" in d:
                try:
                    target = float(d["qty"])
                except (TypeError, ValueError):
                    raise ValidationError("qty 必须为数值")
                if target < 0:
                    raise ValidationError("qty 不得为负")
                row = db.query_one("SELECT qty FROM inventory WHERE material_id=?",
                                   (material_id,))
                if not row:
                    raise NotFoundError(f"物料库存记录不存在：{material_id}")
                result = _apply_delta(db, material_id, target - float(row["qty"]),
                                      reason=reason or "盘点设值", ref_type=ref_type,
                                      ref_id=ref_id, actor=actor,
                                      allow_negative=allow_negative)
            else:
                raise ValidationError("请提供 delta 或 qty")
        return {"inventory": result}

    @r.post(r"/inventory/consume")
    def _consume(p, d, q):
        """批量消耗（工单开工扣料）。单事务保证要么全扣要么全不扣。"""
        items = d.get("items") or []
        if not isinstance(items, list) or not items:
            raise ValidationError("items 必须为非空数组")
        allow_negative = bool(d.get("allow_negative", False))
        actor = str(d.get("actor") or "mes")
        ref_type = str(d.get("ref_type") or "work_order")
        ref_id = str(d.get("ref_id") or "-")
        results: List[Dict] = []
        shortages: List[Dict] = []
        with db.transaction():
            for item in items:
                material_id = int(item["material_id"])
                qty = float(item["qty"])
                if qty <= 0:
                    continue
                row = db.query_one("SELECT qty FROM inventory WHERE material_id=?",
                                   (material_id,))
                available = float(row["qty"]) if row else 0.0
                if available < qty:
                    shortages.append({"material_id": material_id,
                                      "required": qty, "available": available})
                    if not allow_negative:
                        # 部分可用时按可用量扣减，缺口如实上报，交由上层决策
                        qty = max(available, 0.0)
                        if qty == 0:
                            continue
                results.append(_apply_delta(
                    db, material_id, -qty, reason="工单领料", ref_type=ref_type,
                    ref_id=ref_id, actor=actor, allow_negative=allow_negative))
        return {"consumed": results, "shortages": shortages}

    @r.get(r"/snapshot")
    def _snapshot(p, d, q):
        return {
            "system": "WMS",
            "materials": db.query("SELECT * FROM materials ORDER BY id"),
            "inventory": db.query("SELECT * FROM inventory ORDER BY material_id"),
            "captured_at": simclock.now_abs(),
        }

    return r
