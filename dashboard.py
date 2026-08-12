"""编排/看板服务（端口5000）：提供看板数据与插单接口，并托管 dashboard.html。"""
import os
from http_util import Handler, run_server
from config import ORCH_PORT
from orchestrator import ORCH

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
HTML_PATH = os.path.join(STATIC_DIR, "dashboard.html")


def build_router():
    from http_util import Router

    r = Router()

    @r.get(r"/api/health")
    def _health(p, d, q):
        return {"status": "ok", "system": "ORCH"}

    @r.get(r"/api/state")
    def _state(p, d, q):
        return ORCH.state or {"sim_now": 0, "booting": True}

    @r.post(r"/api/orders")
    def _insert(p, d, q):
        return ORCH.insert_order(d)

    @r.post(r"/api/reschedule")
    def _reschedule(p, d, q):
        return ORCH.force_reschedule()

    return r


def run():
    Handler.html_file = HTML_PATH
    run_server(ORCH_PORT, build_router(), "DASHBOARD")


if __name__ == "__main__":
    run()
