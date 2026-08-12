# 贡献指南 / Contributing

感谢参与本项目的建设与优化。请遵循以下约定。

## 开发环境
- Python ≥ 3.10，仅需标准库，无需 `pip install`（PostgreSQL 后端除外）。
- 启动前无需手动建库：`run.py` 启动时自动幂等迁移。
- 本地一键运行：`python run.py`（或 `make run`）。

## 代码风格
- 保持**零三方依赖**的核心约束：业务代码不得引入第三方包；
  仅 PostgreSQL 可选后端允许 `psycopg`，通过抽象层隔离。
- 所有配置走环境变量，新增配置项须在 `app/config.py` 声明并强校验。
- 数据库写操作必须使用 `db.transaction()` 或 `db.execute()`，禁止跨服务直连对方库。

## 测试
- 任何改动须通过 `make test`（pytest，当前 22 例全绿）。
- 新增能力请配套测试，尤其是：幂等、事务原子性、迁移可重放、鉴权。
- 集成测试保持「同进程四角色组网」的端到端覆盖。

## 提交
- 提交信息清晰描述「为什么」，关联需求/Issue。
- 敏感信息（密钥、内部地址）禁止入仓库；通过环境变量 / Secret 注入。
- PR 需通过 CI（多 Python 版本 compileall + 配置校验 + pytest + docker build）。

## 数据库变更
- 不得手写 `DELETE` 清库；通过递增版本号的迁移脚本表达 DDL 变更。
- 迁移必须幂等（`CREATE TABLE IF NOT EXISTS` + `schema_migrations` 记录）。
