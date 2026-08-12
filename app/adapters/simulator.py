"""
模拟器适配器：对接内置 ERP/WMS/MES 参考实现（本平台自带的 REST 服务）。

用于演示、联调与生产切换前的「影子验证」。所有调用走内部 HTTP 客户端，
失败即抛 UpstreamError，与真实适配器行为一致，保证切换零意外。
"""
from __future__ import annotations

from typing import List

from app.config import get_settings
from app.httpclient import internal_client


class _Base:
    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")
        self.client = internal_client()


class SimErpAdapter(_Base):
    def snapshot(self) -> dict:
        return self.client.get(f"{self.base_url}/snapshot")

    def create_order(self, payload: dict) -> dict:
        return self.client.post(f"{self.base_url}/orders", payload)

    def batch_update_order_status(self, items: List[dict], *, actor: str,
                                  reason: str) -> dict:
        return self.client.patch(f"{self.base_url}/orders/batch_status",
                                 {"items": items, "actor": actor, "reason": reason})


class SimWmsAdapter(_Base):
    def snapshot(self) -> dict:
        return self.client.get(f"{self.base_url}/snapshot")

    def consume(self, items: List[dict], *, ref_id: str, actor: str) -> dict:
        return self.client.post(f"{self.base_url}/inventory/consume",
                                {"items": items, "ref_id": ref_id, "actor": actor})

    def adjust(self, material_id: int, delta: float, *, reason: str,
               actor: str) -> dict:
        return self.client.patch(f"{self.base_url}/inventory/{material_id}",
                                 {"delta": delta, "reason": reason, "actor": actor})


class SimMesAdapter(_Base):
    def snapshot(self) -> dict:
        return self.client.get(f"{self.base_url}/snapshot")

    def replace_planned(self, payload: dict) -> dict:
        return self.client.post(f"{self.base_url}/work_orders/replace_planned", payload)

    def create_event(self, payload: dict) -> dict:
        return self.client.post(f"{self.base_url}/events", payload)

    def batch_update_machines(self, items: List[dict]) -> dict:
        return self.client.patch(f"{self.base_url}/machines/batch", {"items": items})

    def batch_update_work_orders(self, items: List[dict]) -> dict:
        return self.client.patch(f"{self.base_url}/work_orders/batch_status",
                                 {"items": items})


def build():
    s = get_settings()
    from app.adapters.base import SourceAdapter
    return SourceAdapter(
        erp=SimErpAdapter(s.erp_url),
        wms=SimWmsAdapter(s.wms_url),
        mes=SimMesAdapter(s.mes_url),
        kind="simulator")
