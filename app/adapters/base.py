"""
适配器抽象接口与统一数据契约。

无论数据来自模拟器还是真实企业系统，采集结果都必须归一化为以下契约后
才能进入排产逻辑。这样排产内核对数据来源完全无感知。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Protocol


@dataclass
class AggregatedContext:
    """排产统一上下文。求解 Agent 的唯一输入。"""
    now: float
    products: Dict[int, dict]
    bom: Dict[int, List[tuple]]
    inventory: Dict[int, float]
    machines: List[dict]
    work_orders: List[dict]
    orders: List[dict]
    pending_orders: List[dict]
    order_status_count: Dict[str, int]
    pending_count: int
    data_quality: float = 1.0            # 0~1，数据完整性评分
    quality_issues: List[str] = field(default_factory=list)

    def to_state_dict(self) -> dict:
        return {
            "now": self.now,
            "machines": self.machines,
            "orders": self.orders,
            "work_orders": self.work_orders,
            "inventory": [{"material_id": k, "qty": v} for k, v in self.inventory.items()],
            "order_status_count": self.order_status_count,
            "pending_count": self.pending_count,
            "products": self.products,
            "data_quality": self.data_quality,
        }


class ErpAdapter(Protocol):
    def snapshot(self) -> dict: ...
    def create_order(self, payload: dict) -> dict: ...
    def batch_update_order_status(self, items: List[dict], *, actor: str,
                                  reason: str) -> dict: ...


class WmsAdapter(Protocol):
    def snapshot(self) -> dict: ...
    def consume(self, items: List[dict], *, ref_id: str, actor: str) -> dict: ...
    def adjust(self, material_id: int, delta: float, *, reason: str,
               actor: str) -> dict: ...


class MesAdapter(Protocol):
    def snapshot(self) -> dict: ...
    def replace_planned(self, payload: dict) -> dict: ...
    def create_event(self, payload: dict) -> dict: ...
    def batch_update_machines(self, items: List[dict]) -> dict: ...
    def batch_update_work_orders(self, items: List[dict]) -> dict: ...


@dataclass
class SourceAdapter:
    """三系统适配器的聚合句柄。"""
    erp: ErpAdapter
    wms: WmsAdapter
    mes: MesAdapter
    kind: str  # simulator | rest
