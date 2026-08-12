# ADR-0005 版本化幂等迁移（绝不清库）

- 状态：已采纳（Accepted）
- 日期：2026-08-12

## 背景
生产数据不可丢失。朴素 `DROP/CREATE` 清库式迁移在企业环境不可接受。

## 决策
- `app/migrations.py` 按版本号维护 `REGISTRY`，每条迁移为 `CREATE TABLE IF NOT EXISTS` / `ALTER TABLE ... ADD COLUMN` 等**增量**语句。
- `schema_migrations` 表记录已应用版本，`migrate()` 跳过已应用项，`migrate_all()` 仅返回本次新增版本。
- 演示数据仅当表为空时灌入（`DB_SEED_ON_EMPTY`），绝不覆盖。
- 启动自动 `migrate_all()`（按角色仅迁移自身库）。

## 结果
- 正向：可安全重复执行、可回放；升级零数据风险；幂等可重入。
- 负向：破坏性 schema 变更需以「新增列+兼容代码」方式演进，不能 `DROP COLUMN`。

## 备选
- ORM 自动迁移：便捷但易触发清库/锁表——否决。
