"""
版本化数据库迁移。

**这是本次重构中最关键的一条修正。** 原实现在每次 `run.py` 启动时执行
`DELETE FROM orders / machines / inventory ...` 重新灌种子数据 —— 在企业环境中
这等于「每次重启就抹掉全部生产数据」，是绝对不可上线的。

现在改为：
- 建表使用 `CREATE TABLE IF NOT EXISTS`，DDL 变更通过递增版本号的迁移脚本表达；
- 已应用的迁移记录在 `schema_migrations` 表中，重复启动幂等；
- 种子数据仅在目标表为空且 `DB_SEED_ON_EMPTY=true` 时灌入；
- 清库能力保留但收敛到显式开关 `DB_RESET_ON_START=true`，且生产环境配置校验直接拒绝。
"""
from __future__ import annotations

import time
from typing import Callable, Dict, List, Tuple

from app.config import get_settings
from app.db import get_database, render_ddl
from app.logging_setup import get_logger

log = get_logger("migrations")

Migration = Tuple[int, str, List[str]]


# ---------------------------------------------------------------- 迁移定义

ERP_MIGRATIONS: List[Migration] = [
    (1, "初始化订单域", [
        """CREATE TABLE IF NOT EXISTS customers(
             id {PK},
             name {TEXT} NOT NULL,
             code {TEXT},
             created_at {REAL})""",
        """CREATE TABLE IF NOT EXISTS products(
             id {PK},
             sku {TEXT} NOT NULL,
             name {TEXT} NOT NULL,
             std_min_per_unit {REAL} NOT NULL,
             req_type {TEXT} NOT NULL,
             active {INT} DEFAULT 1)""",
        """CREATE TABLE IF NOT EXISTS bom(
             id {PK_AUTO},
             product_id {INT} NOT NULL,
             material_id {INT} NOT NULL,
             qty_per_unit {REAL} NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS orders(
             id {PK_AUTO},
             customer_id {INT},
             product_id {INT} NOT NULL,
             qty {INT} NOT NULL,
             due_date {REAL},
             priority {INT} DEFAULT 3,
             status {TEXT} NOT NULL DEFAULT 'pending',
             created_at {REAL},
             updated_at {REAL},
             note {TEXT},
             source {TEXT} DEFAULT 'internal',
             external_id {TEXT})""",
        "CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status)",
        "CREATE INDEX IF NOT EXISTS idx_orders_due ON orders(due_date)",
        "CREATE INDEX IF NOT EXISTS idx_bom_product ON bom(product_id)",
    ]),
    (2, "订单外部单号唯一约束（保证订单接入幂等）", [
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_external "
        "ON orders(external_id)",
    ]),
    (3, "订单状态流转审计", [
        """CREATE TABLE IF NOT EXISTS order_status_history(
             id {PK_AUTO},
             order_id {INT} NOT NULL,
             from_status {TEXT},
             to_status {TEXT} NOT NULL,
             changed_at {REAL} NOT NULL,
             actor {TEXT},
             reason {TEXT})""",
        "CREATE INDEX IF NOT EXISTS idx_osh_order ON order_status_history(order_id)",
    ]),
]

WMS_MIGRATIONS: List[Migration] = [
    (1, "初始化库存域", [
        """CREATE TABLE IF NOT EXISTS materials(
             id {PK},
             name {TEXT} NOT NULL,
             unit {TEXT} NOT NULL,
             safety_stock {REAL} DEFAULT 0)""",
        """CREATE TABLE IF NOT EXISTS inventory(
             material_id {PK},
             qty {REAL} NOT NULL DEFAULT 0,
             reserved_qty {REAL} NOT NULL DEFAULT 0,
             updated_at {REAL})""",
    ]),
    (2, "库存流水（可追溯每一次增减）", [
        """CREATE TABLE IF NOT EXISTS inventory_txn(
             id {PK_AUTO},
             material_id {INT} NOT NULL,
             delta {REAL} NOT NULL,
             balance_after {REAL},
             reason {TEXT},
             ref_type {TEXT},
             ref_id {TEXT},
             actor {TEXT},
             created_at {REAL} NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS idx_inv_txn_material ON inventory_txn(material_id)",
        "CREATE INDEX IF NOT EXISTS idx_inv_txn_ref ON inventory_txn(ref_type, ref_id)",
    ]),
]

MES_MIGRATIONS: List[Migration] = [
    (1, "初始化车间执行域", [
        """CREATE TABLE IF NOT EXISTS machines(
             id {PK},
             name {TEXT} NOT NULL,
             mtype {TEXT} NOT NULL,
             capacity_per_hour {REAL},
             status {TEXT} NOT NULL DEFAULT 'idle',
             available_from {REAL},
             updated_at {REAL})""",
        """CREATE TABLE IF NOT EXISTS work_orders(
             id {PK_AUTO},
             order_id {INT} NOT NULL,
             machine_id {INT},
             product_id {INT},
             qty {INT},
             est_min {REAL},
             start_min {REAL},
             end_min {REAL},
             status {TEXT} NOT NULL DEFAULT 'planned',
             plan_version {INT} DEFAULT 0,
             strategy {TEXT},
             created_at {REAL},
             updated_at {REAL})""",
        """CREATE TABLE IF NOT EXISTS machine_events(
             id {PK_AUTO},
             machine_id {INT} NOT NULL,
             event_type {TEXT} NOT NULL,
             ts {REAL} NOT NULL,
             note {TEXT})""",
        "CREATE INDEX IF NOT EXISTS idx_wo_status ON work_orders(status)",
        "CREATE INDEX IF NOT EXISTS idx_wo_order ON work_orders(order_id)",
        "CREATE INDEX IF NOT EXISTS idx_wo_machine ON work_orders(machine_id, start_min)",
        "CREATE INDEX IF NOT EXISTS idx_ev_machine ON machine_events(machine_id)",
    ]),
    (2, "排产落地幂等表（同一 plan_version 重复提交不产生重复工单）", [
        """CREATE TABLE IF NOT EXISTS commit_log(
             idempotency_key {TEXT} PRIMARY KEY,
             plan_version {INT} NOT NULL,
             strategy {TEXT},
             cancelled_count {INT} DEFAULT 0,
             created_count {INT} DEFAULT 0,
             committed_at {REAL} NOT NULL,
             actor {TEXT})""",
        "CREATE INDEX IF NOT EXISTS idx_commit_version ON commit_log(plan_version)",
    ]),
]

PLATFORM_MIGRATIONS: List[Migration] = [
    (1, "平台域：排产版本、事件、审计", [
        """CREATE TABLE IF NOT EXISTS plan_versions(
             id {PK_AUTO},
             version {INT} NOT NULL,
             strategy {TEXT},
             score {REAL},
             on_time_rate {REAL},
             utilization {REAL},
             shortages {INT},
             makespan {REAL},
             order_count {INT},
             rationale {TEXT},
             candidates_json {TEXT},
             assignments_json {TEXT},
             created_at {REAL} NOT NULL,
             sim_now {REAL})""",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_plan_version ON plan_versions(version)",
        """CREATE TABLE IF NOT EXISTS event_log(
             id {PK_AUTO},
             kind {TEXT} NOT NULL,
             message {TEXT} NOT NULL,
             extra_json {TEXT},
             created_at {REAL} NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS idx_event_created ON event_log(created_at)",
        """CREATE TABLE IF NOT EXISTS audit_log(
             id {PK_AUTO},
             actor {TEXT},
             action {TEXT} NOT NULL,
             target {TEXT},
             result {TEXT},
             detail_json {TEXT},
             request_id {TEXT},
             created_at {REAL} NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_log(created_at)",
    ]),
]

REGISTRY: Dict[str, List[Migration]] = {
    "erp": ERP_MIGRATIONS,
    "wms": WMS_MIGRATIONS,
    "mes": MES_MIGRATIONS,
    "platform": PLATFORM_MIGRATIONS,
}

# 清库时需要删除的表（仅 DB_RESET_ON_START=true 生效）
RESET_TABLES: Dict[str, List[str]] = {
    "erp": ["order_status_history", "orders", "bom", "products", "customers"],
    "wms": ["inventory_txn", "inventory", "materials"],
    "mes": ["commit_log", "machine_events", "work_orders", "machines"],
    "platform": ["audit_log", "event_log", "plan_versions"],
}


# ---------------------------------------------------------------- 执行器

def _ensure_version_table(db) -> None:
    db.executescript(render_ddl(
        """CREATE TABLE IF NOT EXISTS schema_migrations(
             version {INT} PRIMARY KEY,
             name {TEXT} NOT NULL,
             applied_at {REAL} NOT NULL)""", db.backend))


def applied_versions(db) -> set:
    _ensure_version_table(db)
    rows = db.query("SELECT version FROM schema_migrations")
    return {int(r["version"]) for r in rows}


def migrate(name: str) -> List[int]:
    """将指定逻辑库迁移至最新版本，返回本次实际应用的版本列表（幂等）。"""
    db = get_database(name)
    migrations = REGISTRY[name]
    done = applied_versions(db)
    applied: List[int] = []
    for version, title, statements in sorted(migrations):
        if version in done:
            continue
        # 注意：迁移语句使用 executescript，而 Python 的 executescript 会隐式提交既有
        # 事务，因此不能包在 db.transaction() 内。executescript 自身已逐条自动提交，
        # 且 CREATE TABLE IF NOT EXISTS 幂等，可安全重放。
        for raw in statements:
            db.executescript(render_ddl(raw, db.backend))
        db.execute(
            "INSERT INTO schema_migrations(version, name, applied_at) VALUES(?,?,?)",
            (version, title, time.time()))
        applied.append(version)
        log.info("迁移已应用", fields={"db": name, "version": version, "name": title})
    return applied


def reset(name: str) -> None:
    """删除业务表（危险操作，仅测试环境）。"""
    db = get_database(name)
    for table in RESET_TABLES[name]:
        db.executescript(f"DROP TABLE IF EXISTS {table}")
    db.executescript("DROP TABLE IF EXISTS schema_migrations")
    log.warning("数据库已重置", fields={"db": name})


def migrate_all(names: List[str] | None = None) -> Dict[str, List[int]]:
    cfg = get_settings().database
    targets = names or list(REGISTRY.keys())
    result: Dict[str, List[int]] = {}
    for name in targets:
        if cfg.reset_on_start:
            reset(name)
        result[name] = migrate(name)
    return result


def table_is_empty(db, table: str) -> bool:
    row = db.query_one(f"SELECT COUNT(*) AS c FROM {table}")
    return int(row["c"]) == 0 if row else True


def current_version(name: str) -> int:
    db = get_database(name)
    versions = applied_versions(db)
    return max(versions) if versions else 0


def target_version(name: str) -> int:
    return max(v for v, _, _ in REGISTRY[name])


def status() -> Dict[str, Dict[str, int]]:
    return {name: {"current": current_version(name), "target": target_version(name)}
            for name in REGISTRY}
