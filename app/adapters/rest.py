"""
真实系统 REST 适配器：对接企业既有 ERP / WMS / MES。

设计要点：
- 通过 `UPSTREAM_*` 环境变量配置各系统基地址、鉴权与超时；
- 每个系统的字段名往往与本平台内部契约不同，此处集中做**字段映射**，
  企业实施时只需按注释调整映射表，无需触碰排产内核；
- 只读采集走 GET，写回（工单下发、订单状态回写、库存占用）走对应系统的写接口。
  若某企业系统不允许写回（如 MES 只读），可将写方法降级为「产出建议 + 人工确认」，
  详见 docs/INTEGRATION.md「只读集成模式」。

⚠️ 下方字段映射为**示例**：实际字段名需对照目标系统的接口文档确认后再上线。
"""
from __future__ import annotations

from typing import List

from app.config import get_settings
from app.httpclient import HttpClient
from app.logging_setup import get_logger

log = get_logger("adapter.rest")


def _client() -> HttpClient:
    s = get_settings().upstream
    headers = {}
    if s.auth_value:
        headers[s.auth_header] = s.auth_value
    return HttpClient(timeout_s=s.timeout_s, retries=s.retries, backoff_s=s.backoff_s,
                      default_headers=headers, verify_tls=s.verify_tls, target="upstream")


class RestErpAdapter:
    """对接真实 ERP。示例假设 ERP 暴露 /api/master 与 /api/orders。"""

    def __init__(self):
        self.base = get_settings().upstream.erp_base_url.rstrip("/")
        self.client = _client()

    def snapshot(self) -> dict:
        # —— 按企业 ERP 实际接口调整以下三个端点与字段映射 ——
        master = self.client.get(f"{self.base}/api/master")
        orders_raw = self.client.get(f"{self.base}/api/orders?status=open")
        products = [{
            "id": p["productId"], "sku": p.get("sku", ""), "name": p.get("name", ""),
            "std_min_per_unit": float(p["stdMinPerUnit"]),
            "req_type": p["workCenterType"], "active": 1,
        } for p in master.get("products", [])]
        bom = [{"product_id": b["productId"], "material_id": b["materialId"],
                "qty_per_unit": float(b["qtyPerUnit"])}
               for b in master.get("bom", [])]
        orders = [{
            "id": o["orderId"], "customer_id": o.get("customerId"),
            "product_id": o["productId"], "qty": int(o["quantity"]),
            "due_date": float(o["dueDateMinute"]),
            "priority": int(o.get("priority", 3)),
            "status": _map_order_status(o.get("status", "open")),
            "created_at": float(o.get("createdMinute", 0)),
            "external_id": o["orderId"],
        } for o in orders_raw.get("orders", [])]
        return {"products": products, "bom": bom,
                "customers": master.get("customers", []), "orders": orders}

    def create_order(self, payload: dict) -> dict:
        resp = self.client.post(f"{self.base}/api/orders", {
            "productId": payload["product_id"], "quantity": payload["qty"],
            "priority": payload.get("priority", 3),
            "dueDateMinute": payload.get("due_date"),
        })
        return {"order": resp, "created": True}

    def batch_update_order_status(self, items: List[dict], *, actor: str,
                                  reason: str) -> dict:
        # 多数 ERP 无批量接口，退化为逐条 PATCH；如有批量接口请替换为一次调用
        updated = 0
        for item in items:
            self.client.patch(f"{self.base}/api/orders/{item['order_id']}/status",
                              {"status": _unmap_order_status(item["status"]),
                               "operator": actor, "remark": reason})
            updated += 1
        return {"updated": updated}


class RestWmsAdapter:
    def __init__(self):
        self.base = get_settings().upstream.wms_base_url.rstrip("/")
        self.client = _client()

    def snapshot(self) -> dict:
        materials = self.client.get(f"{self.base}/api/materials")
        stock = self.client.get(f"{self.base}/api/stock")
        return {
            "materials": [{"id": m["materialId"], "name": m.get("name", ""),
                           "unit": m.get("unit", ""),
                           "safety_stock": float(m.get("safetyStock", 0))}
                          for m in materials.get("materials", [])],
            "inventory": [{"material_id": s["materialId"],
                           "qty": float(s["onHandQty"]),
                           "reserved_qty": float(s.get("reservedQty", 0))}
                          for s in stock.get("stocks", [])],
        }

    def consume(self, items: List[dict], *, ref_id: str, actor: str) -> dict:
        resp = self.client.post(f"{self.base}/api/stock/issue", {
            "refId": ref_id, "operator": actor,
            "lines": [{"materialId": it["material_id"], "qty": it["qty"]}
                      for it in items]})
        return {"consumed": resp.get("lines", []),
                "shortages": resp.get("shortages", [])}

    def adjust(self, material_id: int, delta: float, *, reason: str,
               actor: str) -> dict:
        return self.client.post(f"{self.base}/api/stock/adjust", {
            "materialId": material_id, "delta": delta,
            "reason": reason, "operator": actor})


class RestMesAdapter:
    def __init__(self):
        self.base = get_settings().upstream.mes_base_url.rstrip("/")
        self.client = _client()

    def snapshot(self) -> dict:
        machines = self.client.get(f"{self.base}/api/equipment")
        wos = self.client.get(f"{self.base}/api/workorders?status=active")
        return {
            "machines": [{"id": m["equipmentId"], "name": m.get("name", ""),
                          "mtype": m["workCenterType"],
                          "capacity_per_hour": float(m.get("capacityPerHour", 0)),
                          "status": _map_machine_status(m.get("state", "idle")),
                          "available_from": float(m.get("availableFromMinute", 0))}
                         for m in machines.get("equipments", [])],
            "work_orders": [{"id": w["workOrderId"], "order_id": w["orderId"],
                             "machine_id": w.get("equipmentId"),
                             "product_id": w.get("productId"),
                             "qty": int(w.get("quantity", 0)),
                             "est_min": float(w.get("estMinute", 0)),
                             "start_min": float(w.get("startMinute", 0)),
                             "end_min": float(w.get("endMinute", 0)),
                             "status": _map_wo_status(w.get("status", "planned"))}
                            for w in wos.get("workOrders", [])],
            "events": [],
        }

    def replace_planned(self, payload: dict) -> dict:
        """将排产结果下发为真实 MES 工单。

        真实 MES 大多不提供「原子替换」语义，因此这里实现为：
        取消旧计划工单 → 下发新计划工单。若目标 MES 支持事务批次接口，
        应替换为该接口以获得原子性。幂等由本平台 commit_log 侧兜底
        （编排器在调用前已检查过 plan_version）。
        """
        cancelled = 0
        active = self.client.get(f"{self.base}/api/workorders?status=planned")
        frozen_before = payload.get("frozen_before")
        frozen_order_ids = set()
        for w in active.get("workOrders", []):
            start = float(w.get("startMinute", 0))
            if frozen_before is not None and start <= float(frozen_before):
                frozen_order_ids.add(w["orderId"])
                continue
            self.client.patch(f"{self.base}/api/workorders/{w['workOrderId']}/cancel",
                              {"reason": "reschedule"})
            cancelled += 1
        created_order_ids = []
        for a in payload.get("assignments", []):
            if a["order_id"] in frozen_order_ids:
                continue
            self.client.post(f"{self.base}/api/workorders", {
                "orderId": a["order_id"], "equipmentId": a["machine_id"],
                "productId": a["product_id"], "quantity": a["qty"],
                "startMinute": a["start_min"], "endMinute": a["end_min"],
                "planVersion": payload.get("plan_version", 0)})
            created_order_ids.append(a["order_id"])
        return {"idempotent": False, "cancelled": cancelled,
                "created": len(created_order_ids),
                "frozen_order_ids": sorted(frozen_order_ids),
                "created_order_ids": created_order_ids}

    def create_event(self, payload: dict) -> dict:
        return {"event_id": None}  # 真实 MES 事件通常由其自身产生，此处不写回

    def batch_update_machines(self, items: List[dict]) -> dict:
        return {"updated": 0}       # 设备状态以 MES 为准，平台不回写

    def batch_update_work_orders(self, items: List[dict]) -> dict:
        updated = 0
        for item in items:
            self.client.patch(
                f"{self.base}/api/workorders/{item['work_order_id']}/status",
                {"status": _unmap_wo_status(item["status"])})
            updated += 1
        return {"updated": updated}


# ---------------------------------------------------------------- 状态映射
# 企业系统的状态字典各不相同，集中在此维护，便于按实际情况调整。

_ORDER_IN = {"open": "pending", "released": "scheduled",
             "wip": "in_production", "closed": "done", "cancelled": "cancelled"}
_ORDER_OUT = {v: k for k, v in _ORDER_IN.items()}
_MACHINE_IN = {"idle": "idle", "running": "busy", "maintenance": "maintenance",
               "down": "breakdown"}
_WO_IN = {"planned": "planned", "running": "running", "completed": "done",
          "cancelled": "cancelled"}
_WO_OUT = {v: k for k, v in _WO_IN.items()}


def _map_order_status(s: str) -> str:
    return _ORDER_IN.get(str(s).lower(), "pending")


def _unmap_order_status(s: str) -> str:
    return _ORDER_OUT.get(s, "open")


def _map_machine_status(s: str) -> str:
    return _MACHINE_IN.get(str(s).lower(), "idle")


def _map_wo_status(s: str) -> str:
    return _WO_IN.get(str(s).lower(), "planned")


def _unmap_wo_status(s: str) -> str:
    return _WO_OUT.get(s, "planned")


def build():
    from app.adapters.base import SourceAdapter
    log.info("使用真实系统 REST 适配器")
    return SourceAdapter(erp=RestErpAdapter(), wms=RestWmsAdapter(),
                         mes=RestMesAdapter(), kind="rest")
