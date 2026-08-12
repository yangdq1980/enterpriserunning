"""端到端冒烟：四角色服务同进程内组网，编排循环完成「聚合→求解→落地」。"""
import os
import threading
import time
import unittest

import app.config as config_mod
from app.adapters.factory import reset_adapters
from app.db import reset_registry
from app.http_util import attach_metrics, create_server
from app.migrations import migrate_all
from app.orchestrator import ORCH
from app.systems.erp import seed_if_empty as erp_seed
from app.systems.wms import seed_if_empty as wms_seed
from app.systems.mes import seed_if_empty as mes_seed
from tests import AppTestCase


def _free_ports(n):
    import socket
    socks = [socket.socket(socket.AF_INET, socket.SOCK_STREAM) for _ in range(n)]
    for s in socks:
        s.bind(("127.0.0.1", 0))
    ports = [s.getsockname()[1] for s in socks]
    for s in socks:
        s.close()
    return ports


class TestIntegration(AppTestCase):

    def test_full_pipeline(self):
        erp_p, wms_p, mes_p, orch_p = _free_ports(4)
        self.set_env(
            APP_ENV="dev", AUTH_ENABLED="false", DATA_SOURCE="simulator",
            SIM_ENABLED="true", SIM_INITIAL_ORDERS="6",
            SIM_NEW_ORDER_MIN_S="9999", SIM_NEW_ORDER_MAX_S="9999",
            METRICS_ENABLED="true",
            SQLITE_DIR=self._tmp,
            ERP_PORT=erp_p, WMS_PORT=wms_p, MES_PORT=mes_p, ORCH_PORT=orch_p,
            ERP_URL=f"http://127.0.0.1:{erp_p}",
            WMS_URL=f"http://127.0.0.1:{wms_p}",
            MES_URL=f"http://127.0.0.1:{mes_p}",
        )
        reset_adapters()
        migrate_all()
        for seed in (erp_seed, wms_seed, mes_seed):
            seed()

        servers = []
        from app.systems.erp import build_router as erp_r
        from app.systems.wms import build_router as wms_r
        from app.systems.mes import build_router as mes_r
        from app.dashboard import build_router as dash_r

        s = config_mod.get_settings()
        for router, port in ((erp_r(), erp_p), (wms_r(), wms_p),
                             (mes_r(), mes_p), (dash_r(), orch_p)):
            attach_metrics(router)
            httpd = create_server("127.0.0.1", port, router)
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            servers.append(httpd)

        loop_thread = threading.Thread(target=ORCH.loop, daemon=True)
        loop_thread.start()

        try:
            # 等待编排循环完成至少一轮聚合与落地
            deadline = time.time() + 12
            while time.time() < deadline:
                st = ORCH.state
                if st and st.get("decision") and st.get("machines"):
                    break
                time.sleep(0.5)

            st = ORCH.state
            self.assertIsNotNone(st, "编排器未产出状态")
            self.assertFalse(st.get("booting"), "仍处于 booting")
            self.assertTrue(st.get("healthy"), "编排器应健康")
            self.assertGreater(len(st.get("machines") or []), 0, "应有设备")
            self.assertIsNotNone(st.get("decision"), "应产生排产决策")
            self.assertGreaterEqual(st.get("plan_version", 0), 1, "应有计划版本")
            self.assertIn("work_orders", st)
        finally:
            ORCH.stop()
            for httpd in servers:
                try:
                    httpd.shutdown()
                except Exception:
                    pass
            reset_adapters()
            reset_registry()


if __name__ == "__main__":
    unittest.main()
