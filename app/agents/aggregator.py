"""
采集 + 汇总 Agent。

职责：通过适配器拉取 ERP/WMS/MES 快照，归一化为统一排产上下文 `AggregatedContext`，
并做**数据完整性校验**——这是原实现完全缺失、却对生产至关重要的一环。

数据质量评分（0~1）用于编排器决策：低于 `SCHED_MIN_DATA_QUALITY` 阈值时放弃本轮落地，
宁可维持现状，也不用残缺数据覆盖车间在执行的计划。
"""
from __future__ import annotations

from typing import Dict, List, Tuple

from app import simclock
from app.adapters import get_adapters
from app.adapters.base import AggregatedContext
from app.config import get_settings
from app.errors import UpstreamError
from app.logging_setup import get_logger

log = get_logger("agent.aggregator")


def _index_products(erp: dict) -> Tuple[Dict[int, dict], Dict[int, List[tuple]]]:
    products = {int(p["id"]): p for p in erp.get("products", [])}
    bom: Dict[int, List[tuple]] = {}
    for b in erp.get("bom", []):
        bom.setdefault(int(b["product_id"]), []).append(
            (int(b["material_id"]), float(b["qty_per_unit"])))
    return products, bom


def _assess_quality(erp: dict, wms: dict, mes: dict,
                    products: Dict[int, dict]) -> Tuple[float, List[str]]:
    """给采集数据打完整性评分。缺主数据是致命问题，缺个别流水是轻微问题。"""
    issues: List[str] = []
    score = 1.0
    if not products:
        issues.append("ERP 未返回任何产品主数据")
        score -= 0.5
    if not mes.get("machines"):
        issues.append("MES 未返回任何设备")
        score -= 0.4
    if "inventory" not in wms:
        issues.append("WMS 未返回库存数据")
        score -= 0.3
    # 订单引用了不存在的产品：无法计算工时，属结构性缺陷
    orphan = [o for o in erp.get("orders", [])
              if o.get("status") == "pending" and int(o["product_id"]) not in products]
    if orphan:
        issues.append(f"{len(orphan)} 张待排订单引用了缺失的产品主数据")
        score -= min(0.3, 0.05 * len(orphan))
    return max(0.0, round(score, 3)), issues


def aggregate() -> AggregatedContext:
    adapters = get_adapters()
    # 采集：任一系统不可用都会抛 UpstreamError，由编排器捕获后跳过本轮
    erp = adapters.erp.snapshot()
    wms = adapters.wms.snapshot()
    mes = adapters.mes.snapshot()

    products, bom = _index_products(erp)
    inventory = {int(i["material_id"]): float(i["qty"])
                 for i in wms.get("inventory", [])}
    machines = mes.get("machines", [])
    work_orders = mes.get("work_orders", [])
    orders = erp.get("orders", [])

    max_pending = get_settings().scheduling.max_pending_per_run
    pending: List[dict] = []
    for o in orders:
        if o.get("status") != "pending":
            continue
        product = products.get(int(o["product_id"]))
        if not product:
            continue  # 质量评分已记录，跳过不可解析订单
        qty = int(o["qty"])
        processing = qty * float(product["std_min_per_unit"])
        needs = [(mid, qty * qpu) for (mid, qpu) in bom.get(int(o["product_id"]), [])]
        pending.append({
            "order_id": int(o["id"]),
            "product_id": int(o["product_id"]),
            "product_name": product["name"],
            "req_type": product["req_type"],
            "qty": qty,
            "processing_minutes": processing,
            "material_needs": needs,
            "due_date": float(o["due_date"]),
            "priority": int(o.get("priority", 3)),
            "created_at": float(o.get("created_at", 0)),
            "customer_id": o.get("customer_id"),
        })
    # 按创建时间稳定排序，超限时优先处理更早的订单，保证公平与可复现
    pending.sort(key=lambda x: (x["created_at"], x["order_id"]))
    truncated = False
    if len(pending) > max_pending:
        log.warning("待排订单超过单轮上限，本轮截断",
                    fields={"total": len(pending), "limit": max_pending})
        pending = pending[:max_pending]
        truncated = True

    status_count: Dict[str, int] = {}
    for o in orders:
        status_count[o["status"]] = status_count.get(o["status"], 0) + 1

    quality, issues = _assess_quality(erp, wms, mes, products)
    if truncated:
        issues.append("待排订单超限截断（不影响已采集数据质量）")

    return AggregatedContext(
        now=simclock.now_abs(),
        products=products,
        bom=bom,
        inventory=inventory,
        machines=machines,
        work_orders=work_orders,
        orders=orders,
        pending_orders=pending,
        order_status_count=status_count,
        pending_count=len(pending),
        data_quality=quality,
        quality_issues=issues,
    )
