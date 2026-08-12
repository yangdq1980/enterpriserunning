"""采集 Agent：对应 ERP / WMS / MES，各自通过 REST API 拉取本系统实时快照。"""
from config import ERP_URL, WMS_URL, MES_URL
import api


class CollectorAgent:
    def __init__(self, name, base_url, snapshot_path="/snapshot"):
        self.name = name
        self.base_url = base_url
        self.snapshot_path = snapshot_path

    def collect(self):
        resp = api.get(self.base_url + self.snapshot_path)
        resp["_agent"] = self.name
        return resp


def erp_collector():
    return CollectorAgent("ERP-Collector", ERP_URL).collect()


def wms_collector():
    return CollectorAgent("WMS-Collector", WMS_URL).collect()


def mes_collector():
    return CollectorAgent("MES-Collector", MES_URL).collect()
