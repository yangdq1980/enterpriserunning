# 运维手册（Operations）

> 部署见 `DEPLOY.md`，安全见 `SECURITY.md`，接口见 `API.md`。

---

## 1. 进程与端口

| 角色 | 端口 | 进程启动 |
|---|---|---|
| orchestrator | 5000 | `python run.py --role orchestrator` |
| erp | 5101 | `python run.py --role erp` |
| wms | 5102 | `python run.py --role wms` |
| mes | 5103 | `python run.py --role mes` |
| generator | — | `python run.py --role generator`（模拟器驱动） |
| all | 全部 | `python run.py` |

端口可经 `ORCH_PORT/ERP_PORT/WMS_PORT/MES_PORT` 调整；绑定地址 `BIND_HOST`（默认 `127.0.0.1`，多机部署改为 `0.0.0.0` 并确保仅内网可达）。

---

## 2. 健康探针

| 探针 | 含义 | 用法 |
|---|---|---|
| `GET /health` | 进程存活 | Liveness |
| `GET /readyz` | 就绪（编排器要求 `state.updated_at` 存在） | Readiness |
| `GET /metrics` | Prometheus 文本指标 | 监控抓取 |

```bash
curl -s http://localhost:5000/readyz
# {"status":"ready","healthy":true,"plan_version":5}
curl -s http://localhost:5101/readyz
```

K8s 已在清单内置探针；systemd 可用外部 `curl` 探活脚本配合 `systemd` `Restart=on-failure`。

---

## 3. 日志

- 字段化日志（`app/logging_setup.py`），级别 `LOG_LEVEL`（默认 `INFO`），格式 `LOG_FORMAT=json|text`。
- 关键事件：启动、迁移结果、聚合上下文质量、求解决策 `rationale`、MES 提交（含 `created`/`idempotent`/`plan_version`）、上游 `UpstreamError`（跳过本轮）。
- 排障优先看编排器日志中 `plan_version` 是否持续增长、`healthy` 是否为 `true`、`data_quality` 是否下降。

---

## 4. 配置核查与迁移

```bash
python run.py --print-config        # 打印当前生效配置（脱敏）
python -m app.cli config            # 同上（CLI 入口）
python -m app.cli migrate           # 幂等迁移至最新（启动已自动执行）
python -m app.cli check-db          # 校验迁移完整性，全部达标退出码 0
python -m app.cli seed              # 仅空表灌演示数据
```

> 数据库**启动即自动幂等迁移**，无需手动建库。迁移只增不改、绝不清库。

---

## 5. 常见故障与处置

| 现象 | 可能原因 | 处置 |
|---|---|---|
| 启动报 `database is locked` / `readonly database` | 上一进程被强杀仍持 SQLite 锁（孤儿 `-wal/-shm`） | 结束遗留 `python` 进程后重启；或 `SQLITE_DIR=./data2 python run.py` 换目录；默认 `DELETE` 日志模式已避免复发 |
| 端口绑定失败 | 端口被占用 | 换 `xxx_PORT` 或结束占用进程 |
| 生产启动校验失败 | 关鉴权 / CORS=* / 模拟器开启 / 密钥为空 | 按 `SECURITY.md` 第 4 节补齐 |
| `DATA_SOURCE=rest` 后编排器空转 | 上游 URL/令牌/网络不通 | 检查 `UPSTREAM_*_URL`、`UPSTREAM_AUTH_VALUE`、网络；看 `UpstreamError` 日志 |
| `data_quality` 持续偏低 | 某系统快照缺失/字段不全 | 查 `quality_issues`；低于 `SCHED_MIN_DATA_QUALITY` 会跳过下发 |
| 计划不再更新 / `plan_version` 停滞 | 上游异常致每轮跳过 | 恢复上游后下一周期自动恢复；可 `POST /api/reschedule` 强制重排 |
| 已下发工单被重排覆盖 | 未正确传 `frozen_before` | 重排时携带 `frozen_before`，结束时间 `<=` 该值的工单被保留 |

---

## 6. 备份与恢复

- **SQLite**：直接冷备 `SQLITE_DIR/*.db`（含 `-wal/-shm`）。建议在低峰期、进程停止或只读副本上拷贝。
- **PostgreSQL**：用 `pg_dump` 定期备份 `schema_migrations` 与各业务表。
- 因迁移幂等且只增不改，**恢复时直接还原文件/库即可，无需重跑 DDL**；若需，可 `migrate` 补齐新增表。
- 回滚策略：保留上一镜像/版本；数据层向前兼容（新列有默认值），旧版本进程可继续读写旧结构。

---

## 7. 升级

1. 拉取新代码，读 `CHANGELOG.md` 与 `docs/adr/` 确认迁移新增项。
2. （可选）`python -m app.cli check-db` 基线核对。
3. 滚动重启：`docker compose up -d` / `kubectl rollout restart` / `systemctl restart smart-scheduling@<role>`。
4. 启动即自动 `migrate`；观察 `/readyz` 与编排器 `plan_version` 恢复增长。
5. 升级回退：若新版本异常，`git checkout <旧标签>` 并重启（数据向前兼容，通常无需回滚库）。

---

## 8. 容量与调优

- SQLite 适用百万行级、单节点写入；更高并发/多副本用 `DB_BACKEND=postgres`（`PG_DSN`）。
- 排产节奏：`SCHED_LOOP_INTERVAL_S`（循环间隔）、`SCHED_MAX_PENDING_PER_RUN`（单轮处理上限）、`SCHED_SETUP_MIN`（冷启动）、`SCHED_FROZEN_WINDOW_MIN`（冻结窗口）。
- 策略权重：`SCHED_P_MAKESPAN/SCHED_P_SHORTAGE/SCHED_W_ON_TIME/SCHED_W_UTILIZATION` 影响决策选优。
- 模拟器：`SIM_*` 系列控制演示节奏与事件概率。
