"""
运维 / 维护命令行。

常见用法：
  python -m app.cli config           # 打印生效配置（敏感值脱敏）
  python -m app.cli migrate          # 将全部逻辑库迁移至最新版本（幂等）
  python -m app.cli check-db         # 校验迁移状态，全部达标退出码 0，否则 1
  python -m app.cli seed             # 迁移后为空表灌入演示主数据（仅空表生效）

所有命令均先完成配置装载与日志初始化，再操作数据库。
"""
from __future__ import annotations

import sys

from app.config import get_settings, print_effective_config
from app.logging_setup import setup_logging
from app.migrations import migrate_all, status


def _bootstrap() -> None:
    settings = get_settings()
    setup_logging(settings.log_level, settings.log_format)


def cmd_config(_args) -> int:
    _bootstrap()
    print_effective_config()
    return 0


def cmd_migrate(_args) -> int:
    _bootstrap()
    result = migrate_all()
    for name, versions in result.items():
        print(f"  {name}: 应用迁移 {versions if versions else '(已是最新)'}")
    print("迁移完成")
    return 0


def cmd_check_db(_args) -> int:
    _bootstrap()
    applied = migrate_all()
    st = status()
    ok = True
    print("数据库迁移状态：")
    for name, info in st.items():
        same = info["current"] >= info["target"]
        ok = ok and same
        flag = "OK " if same else "ERR"
        print(f"  [{flag}] {name}: current={info['current']} target={info['target']}"
              f" (本轮应用 {applied.get(name)})")
    if not ok:
        print("存在未应用的迁移，请检查 DB 权限或手动 migrate", file=sys.stderr)
        return 1
    print("全部逻辑库迁移已就绪")
    return 0


def cmd_seed(_args) -> int:
    _bootstrap()
    migrate_all()
    from app.systems.erp import seed_if_empty as erp_seed
    from app.systems.wms import seed_if_empty as wms_seed
    from app.systems.mes import seed_if_empty as mes_seed
    for seed in (erp_seed, wms_seed, mes_seed):
        try:
            seed()
        except Exception as exc:  # 种子失败不应中断其他库
            print(f"种子失败 {seed.__module__}: {exc}", file=sys.stderr)
    print("种子完成（仅空表灌入，已有数据不受影响）")
    return 0


_COMMANDS = {
    "config": cmd_config,
    "migrate": cmd_migrate,
    "check-db": cmd_check_db,
    "seed": cmd_seed,
}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print("可用命令：")
        for name in _COMMANDS:
            print(f"  {name}")
        return 0
    name, *rest = argv
    handler = _COMMANDS.get(name)
    if not handler:
        print(f"未知命令：{name}", file=sys.stderr)
        return 2
    return handler(rest)


if __name__ == "__main__":
    raise SystemExit(main())
