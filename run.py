"""
生产级启动入口。

用法：
  python run.py                          # 等同 ROLE=all，单进程拉起全部组件（开发/演示/容器默认）
  python run.py --role erp               # 仅 ERP 系统服务（端口 ERP_PORT）
  python run.py --role wms               # 仅 WMS 系统服务
  python run.py --role mes               # 仅 MES 系统服务
  python run.py --role orchestrator      # 编排循环 + 看板/API（端口 ORCH_PORT）
  python run.py --role generator         # 仅数据生成器（SIM_ENABLED=true 时才有意义）
  python run.py --role all               # 全部组件（默认）
  python run.py --print-config           # 打印生效配置后退出

角色化部署说明：
  生产环境建议把 erp/wms/mes 拆到独立进程或容器，orchestrator 通过 ERP_URL/WMS_URL/
  MES_URL 指向它们；编排器会先等待三套系统端口就绪再启动循环。DATA_SOURCE=rest 时
  三套系统退化为「真实企业系统的适配代理」，编排逻辑不变（采集与决策解耦）。

停机：收到 SIGTERM/SIGINT 时停止接收新连接、停止后台线程后退出（容器滚动更新必需）。
"""
from __future__ import annotations

import argparse
import sqlite3
import threading

from app.config import get_settings
from app.http_util import (create_server, install_signal_handlers, run_server,
                           attach_metrics, wait_for_port)
from app.logging_setup import setup_logging
from app.metrics import build_info

ROLES = ("erp", "wms", "mes", "orchestrator", "generator", "all")


def _migration_targets(role: str):
    """按角色仅迁移本角色拥有的逻辑库，避免多容器共享卷时争抢同一文件。

    erp/wms/mes 各自独占其库；orchestrator/generator 仅写 platform
    （plan_versions / event_log / audit_log），其余系统经 HTTP 读取，不直连库。
    """
    if role == "all":
        return ["erp", "wms", "mes", "platform"]
    if role in ("erp", "wms", "mes"):
        return [role]
    return ["platform"]


def _build_system_servers(settings, role: str):
    """按角色构造需要监听的 HTTP 服务。返回 (servers, background_threads)。"""
    servers = []
    threads = []

    def add_system(module_name: str, port: int):
        from app import systems
        mod = getattr(systems, module_name)
        router = mod.build_router()
        attach_metrics(router)
        servers.append(create_server(settings.bind_host, port, router))

    if role in ("erp", "all"):
        add_system("erp", settings.erp_port)
    if role in ("wms", "all"):
        add_system("wms", settings.wms_port)
    if role in ("mes", "all"):
        add_system("mes", settings.mes_port)

    # 编排 / 看板服务
    if role in ("orchestrator", "all"):
        from app.dashboard import build_router as dash_router
        servers.append(create_server(settings.bind_host, settings.orch_port,
                                     dash_router()))

    # 编排循环：orchestrator / all 角色才驱动（generator 不驱动大脑）
    if role in ("orchestrator", "all"):
        from app.orchestrator import ORCH
        t = threading.Thread(target=ORCH.loop, name="orchestrator", daemon=True)
        threads.append(t)

    # 数据生成器：仅 SIM_ENABLED 时有意义，且需编排器/系统就绪
    if role in ("generator", "all") and settings.simulation.enabled:
        from app.generator import Generator
        gen = Generator()
        t = threading.Thread(target=gen.run, name="generator", daemon=True)
        threads.append(t)

    return servers, threads


def _seed_for_role(settings, role: str) -> None:
    if role == "all":
        targets = ("erp", "wms", "mes")
    elif role in ("erp", "wms", "mes"):
        targets = (role,)
    else:
        return
    from app.systems.erp import seed_if_empty as erp_seed
    from app.systems.wms import seed_if_empty as wms_seed
    from app.systems.mes import seed_if_empty as mes_seed
    seeds = {"erp": erp_seed, "wms": wms_seed, "mes": mes_seed}
    for name in targets:
        try:
            seeds[name]()
        except Exception as exc:
            from app.logging_setup import get_logger
            get_logger("boot").warning("种子失败", fields={"db": name, "error": str(exc)})


def _wait_for_upstreams(settings, role: str) -> None:
    """编排器与系统分进程部署时，先等三套系统端口就绪。"""
    if role != "orchestrator":
        return
    for label, url in (("ERP", settings.erp_url), ("WMS", settings.wms_url),
                       ("MES", settings.mes_url)):
        if not url.startswith(("http://", "https://")):
            continue
        host, _, port_s = url.rpartition(":")
        host = host.replace("http://", "").replace("https://", "")
        try:
            port = int(port_s)
        except ValueError:
            continue
        if not wait_for_port(host, port, timeout_s=30.0):
            from app.logging_setup import get_logger
            get_logger("boot").warning(
                "上游未就绪，编排器将进入循环后自动跳过（保持计划）",
                fields={"system": label, "url": url})


def main() -> int:
    parser = argparse.ArgumentParser(description="智能排产协作系统启动入口")
    parser.add_argument("--role", default=None, choices=ROLES,
                        help="进程角色（默认 ROLE 环境变量或 all）")
    parser.add_argument("--print-config", action="store_true",
                        help="打印生效配置后退出")
    args = parser.parse_args()

    # 配置：优先命令行/环境变量
    settings = get_settings()
    role = args.role or "all"

    setup_logging(settings.log_level, settings.log_format)
    build_info.set(1, version=settings.version, env=settings.env,
                   app=settings.app_name)

    if args.print_config:
        from app.config import print_effective_config
        print_effective_config()
        return 0

    from app.logging_setup import get_logger
    log = get_logger("boot")
    log.info("启动", fields={"role": role, "env": settings.env,
                             "data_source": settings.data_source,
                             "sim": settings.simulation.enabled})

    # 幂等迁移：每个进程启动时仅迁移本角色拥有的库（生产绝不 DELETE 清库）
    from app.migrations import migrate_all
    try:
        migrate_all(_migration_targets(role))
    except sqlite3.OperationalError as exc:
        msg = str(exc).lower()
        if "locked" in msg or "readonly" in msg:
            log.error("数据库被占用，无法迁移",
                      fields={"error": str(exc),
                              "hint": "上一会话遗留的 python run.py 仍持有 SQLite 锁；"
                                      "请先结束该进程（任务管理器结束 python.exe，"
                                      "或 taskkill /F /IM python.exe）再运行；"
                                      "或改用独立目录：SQLITE_DIR=./data2 python run.py"})
            return 3
        raise

    _seed_for_role(settings, role)
    _wait_for_upstreams(settings, role)

    servers, threads = _build_system_servers(settings, role)
    if not servers and not threads:
        log.error("当前角色未产生任何服务或线程", fields={"role": role})
        return 2

    def _on_stop():
        from app.orchestrator import ORCH
        ORCH.stop()
        try:
            from app.generator import Generator
            Generator().stop()
        except Exception:
            pass

    install_signal_handlers(servers, on_stop=_on_stop)

    for t in threads:
        t.start()

    log.info("组件就绪", fields={"servers": len(servers), "threads": len(threads)})

    # 每个 HTTP 服务必须在独立线程中 serve_forever：ThreadingHTTPServer 仅对「连接」并发，
    # serve_forever 本身会阻塞；若顺序调用，只有第一个服务能监听，其余永远起不来。
    server_threads = []
    for httpd in servers:
        st = threading.Thread(
            target=httpd.serve_forever,
            kwargs={"poll_interval": 0.3},
            name=f"http-{httpd.server_address[1]}",
            daemon=True)
        st.start()
        server_threads.append(st)

    try:
        for st in server_threads:
            st.join()
    finally:
        for httpd in servers:
            httpd.server_close()
        log.info("全部服务已停止")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
