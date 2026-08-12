# 变更日志 / Changelog

本文件记录每次发布的显著变更。格式参考 [Keep a Changelog](https://keepachangelog.com/)。

## [0.1.0] - 2026-08-12

### 新增
- 零三方依赖内核：仅用 Python 标准库实现 HTTP 服务、SQLite/PostgreSQL 访问、并发与调度。
- 角色化进程拆分：`run.py --role erp|wms|mes|orchestrator|generator|all`。
- 配置全量环境变量化（`app/config.py` 强校验，生产环境拒绝关闭鉴权 / CORS 通配 / 启用模拟器）。
- 版本化数据库迁移（`app/migrations.py`，幂等、绝不清库；种子数据仅空表灌入）。
- MES 原子排产落地 `POST /work_orders/replace_planned`：单事务「取消旧+建新」、幂等键、
  冻结窗口 `frozen_before`。
- 可观测性：`/health`、`/readyz`、`/metrics`（Prometheus 文本格式）。
- 部署产物：Dockerfile、docker-compose.yml、Kubernetes 清单、systemd 单元、Nginx 反代配置、CI 工作流。
- 测试套件：配置 / 求解器 / 鉴权 / MES 落地 / 迁移 / 四角色集成，共 22 例。

### 修复
- 写入同线程重入死锁：`db.py` 写锁改为 `threading.RLock()`。
- 多 HTTP server 单线程阻塞：每个 server 在独立守护线程 `serve_forever`。
- 字段契约不一致：求解器 `processing_min` 与 MES 表列 `est_min` 兼容。
- **数据库锁健壮性**（2026-08-12）：默认日志模式由 `WAL` 改为 `DELETE`，
  避免进程被强杀后留下持久 `-wal` 锁导致新进程打开库即 `database is locked` /
  `readonly`；新增写操作重试退避与「按角色仅迁移自身库」，消除多容器争抢同一文件。
