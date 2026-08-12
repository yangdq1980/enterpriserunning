"""
编排 / 看板服务（端口 ORCH_PORT）。

- 提供看板数据 `/api/state`、插单 `/api/orders`、强制重排 `/api/reschedule`；
- 托管 `dashboard.html` 静态看板；
- 挂载 `/metrics` 供 Prometheus 拉取；
- `/readyz` 用于 Kubernetes 就绪探针（编排器尚未产出有效状态时返回 not_ready）。

注意：编排计算循环由 `app.orchestrator.ORCH.loop()` 驱动，本服务只负责把
`ORCH.state` 暴露给看板、并把人工操作回灌给编排器。两者在同一进程内协作，
角色化部署时本服务随 `orchestrator` 角色启动。
"""
from __future__ import annotations

from typing import Dict

from app import metrics
from app.config import STATIC_DIR, get_settings
from app.http_util import Router, attach_metrics
from app.orchestrator import ORCH
from app.security import PUBLIC


def build_router() -> Router:
    r = Router("orchestrator", static_dir=STATIC_DIR, index_file="dashboard.html")
    attach_metrics(r)

    @r.public_get(r"/health")
    def _health(p, d, q):
        return {"status": "ok", "system": "ORCH"}

    @r.public_get(r"/readyz")
    def _readyz(p, d, q):
        # 编排器尚未产出过有效状态（首轮聚合未完成 / 上游不可用）时不视为就绪
        ready = bool(ORCH.state and ORCH.state.get("updated_at"))
        return {"status": "ready" if ready else "not_ready",
                "healthy": ORCH.healthy,
                "plan_version": ORCH.plan_version}

    @r.get(r"/api/state")
    def _state(p, d, q):
        return ORCH.state or {"sim_now": 0, "booting": True}

    @r.post(r"/api/orders")
    def _insert_order(p, d, q):
        return ORCH.insert_order(d)

    @r.post(r"/api/reschedule")
    def _reschedule(p, d, q):
        return ORCH.force_reschedule()

    return r


def run() -> None:
    from app.http_util import run_server

    s = get_settings()
    run_server(s.bind_host, s.orch_port, build_router(),
               name="orchestrator")


if __name__ == "__main__":
    run()
