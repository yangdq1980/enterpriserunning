# 设计方案（Design）

> 适用范围：工业智能排产多 Agent 协作系统（Smart Scheduling）。
> 配套文档：`QUICKSTART.md`（快速上手）、`DEPLOY.md`（部署）、`OPERATIONS.md`（运维）、`API.md`（接口）、`SECURITY.md`（安全）、`INTEGRATION.md`（对接）、`GITHUB.md`（共享）。

---

## 1. 目标与约束

### 1.1 业务目标
将 ERP（订单/物料/BOM）、WMS（库存/发料）、MES（设备/工单）三套企业系统聚合为统一排产上下文，由编排器（Orchestrator）周期性求解并下发给 MES 执行，并支持人工插单、重排与多策略对比决策。

### 1.2 关键约束（决定架构走向）
- **零三方依赖**：内核仅使用 Python 标准库。降低企业内网部署的合规与供应链风险，无需 `pip install`。
- **可环境切换**：同一套排产逻辑，既能用模拟器演示，也能通过 REST 适配器对接真实企业系统（`DATA_SOURCE=simulator|rest`）。
- **生产可部署**：配置全量环境变量化、启动强校验、数据库幂等迁移、进程可角色化拆分、具备可观测性探针。
- **数据不丢失**：迁移仅新增表/列、绝不 `DELETE` 清库；演示数据仅在空表时灌入。

---

## 2. 整体架构

```
                          ┌─────────────────────────────┐
                          │        Orchestrator         │  :5000
                          │  (聚合→求解→决策→下发→事件)  │
                          └───────┬───────┬───────┬─────┘
              聚合/下发(REST)    │       │       │
              ┌─────────────────┘       │       └─────────────────┐
              ▼                         ▼                         ▼
        ┌──────────┐            ┌──────────┐              ┌──────────┐
        │   ERP    │            │   WMS    │              │   MES    │
        │  :5101   │            │  :5102   │              │  :5103   │
        │ 订单/BOM │            │ 库存/发料│              │设备/工单 │
        └──────────┘            └──────────┘              └──────────┘
              ▲                         ▲                         │
              │        事件回流          │                         │
              └─────────────────────────┴─────────────────────────┘
                          ┌──────────────────────┐
                          │   Generator(模拟器)   │  驱动订单/维护事件
                          └──────────────────────┘
```

### 2.1 角色（Role）划分
| 角色 | 端口 | 职责 | 数据源 |
|---|---|---|---|
| `erp` | 5101 | 产品/BOM/客户/订单/快照 | 自身库 + 适配器 |
| `wms` | 5102 | 物料/库存/发料/库存流水 | 自身库 + 适配器 |
| `mes` | 5103 | 设备/工单/事件/提交日志 | 自身库 + 适配器 |
| `orchestrator` | 5000 | 聚合、求解、决策、下发、看板 | 经 REST 调三系统 |
| `generator` | — | 模拟器驱动：随机新订单、设备维护、补货 | 写 ERP/WMS/MES |
| `all` | 全部 | 单进程拉起上述全部（开发/演示） | — |

`run.py --role <role>` 控制启动哪个角色。生产推荐**四进程/四容器**拆分，编排器经 `ERP_URL/WMS_URL/MES_URL` 指向三系统。

### 2.2 分层
- **接入层** `app/http_util.py`：基于 `http.server` 的 `ThreadingHTTPServer` + 路由 `Router`（正则匹配、`role` 权限声明、CORS、安全头、JSON 封装、原始 `RawResponse` 用于 `/metrics`）。
- **业务层** `app/systems/*`：ERP/WMS/MES 各自的 HTTP 服务与领域逻辑。
- **编排层** `app/orchestrator.py`：周期循环、聚合、求解调度、决策、提交、事件回流。
- **算法层** `app/solver.py`：多策略求解（EDD/SS/平衡等），产出候选计划与 KPI。
- **决策层** `app/decide.py`：基于 KPI 选优；可接 LLM（`LLM_ENABLED`）。
- **数据层** `app/db.py` + `app/migrations.py`：SQLite/PostgreSQL 访问、版本化幂等迁移。
- **适配层** `app/adapters/*`：模拟器与 REST 两种数据源归一化为统一契约 `AggregatedContext`。
- **配置层** `app/config.py`：环境变量 → 强校验 `Settings`（frozen dataclass）。
- **可观测层** `app/dashboard.py` + `app/http_util.attach_metrics`：看板、健康探针、`/metrics`。

---

## 3. 数据流（一次排产循环）

1. **聚合（Aggregate）**：编排器经适配器向三系统拉取 `snapshot`，归一化为 `AggregatedContext`（`now/products/bom/inventory/machines/work_orders/orders/pending_orders/order_status_count/pending_count/data_quality`）。
2. **求解（Solve）**：`solver.solve(ctx)` 返回 `{plans:[...], order_count}`，每个 plan 含 `strategy/assignments/kpis/score/deferred_orders`。
3. **决策（Decide）**：`decide.decide(result)` 依据 KPI（`makespan/on_time_rate/utilization/shortages/deferred/orders`）选择 `chosen_strategy/chosen_plan`，产出 `rationale`；可选 `llm_used`。
4. **提交（Commit）**：编排器将选中计划经 REST 下发 MES `POST /work_orders/replace_planned`，MES 在**单事务**内原子完成「取消旧计划 + 建新计划」，并按 `idempotency_key` 幂等、按 `frozen_before` 保留已冻结工单。
5. **事件回流（Events）**：MES/ERP/WMS 产生的事件经 `POST /events` 回流，供看板实时展示与审计。
6. **休眠**：按 `SCHED_LOOP_INTERVAL_S` 进入下一轮（首个周期 `SCHED_SETUP_MIN` 等参数控制冷启动）。

---

## 4. 关键设计决策（摘要，详见 `docs/adr/`）

- **零三方依赖内核**：内网合规与供应链安全优先。
- **角色化进程拆分而非线程拆分**：进程级隔离，便于独立扩缩容、故障隔离与水平扩展。
- **适配器归一化**：排产内核对数据来源无感知，模拟器与真实系统可无缝切换。
- **单事务原子提交 + 幂等键 + 冻结窗口**：保证 MES 计划切换不出现「半切换」、可安全重放、已下发执行的工单不被覆盖。
- **版本化幂等迁移**：`schema_migrations` 记录已应用版本，`CREATE TABLE IF NOT EXISTS` 可安全重放，绝不清库。
- **配置强校验**：生产环境拒绝「关鉴权 / CORS 通配 / 启用模拟器」三类危险组合。
- **SQLite 默认 DELETE 日志模式**：进程被强杀不留持久 `-wal` 锁，下次启动自动回滚恢复（可经 `SQLITE_JOURNAL_MODE=WAL` 切回）。

---

## 5. 模块边界与扩展点

| 扩展点 | 位置 | 说明 |
|---|---|---|
| 新增排产策略 | `app/solver.py` | 实现策略函数并注册到策略表 |
| 新增数据源 | `app/adapters/` | 实现 `ErpAdapter/WmsAdapter/MesAdapter` 协议 |
| 新增决策逻辑 | `app/decide.py` | 替换或增强选优与 LLM 调用 |
| 新增 HTTP 端点 | `app/systems/*` 与 `app/dashboard.py` | 用 `Router.get/post` 声明并指定 `role` |
| 新增迁移 | `app/migrations.py` | 追加 `REGISTRY[name].append((version, title, [ddl]))` |

详见各模块 docstring 与对应文档。
