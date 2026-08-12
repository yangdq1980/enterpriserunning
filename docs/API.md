# API 参考（API Reference）

> 所有接口返回 JSON，统一结构 `{ "ok": true, "data": ... }` 或错误 `{ "ok": false, "error": "...", "code": ... }`。
> 受保护接口需在请求头携带 `Authorization: Bearer <API_KEY>`。鉴权模型见 `SECURITY.md`。

## 1. 鉴权快速说明

- `AUTH_ENABLED=false`（仅 dev 默认）时所有接口免鉴权。
- 生产必须 `AUTH_ENABLED=true`，并配置 `API_KEYS=key:role,key2:role2`，`role ∈ reader/writer/admin`。
- 端点按 `role` 分级：`public_get` 免鉴权；`get` 默认需 `reader`；`post/put/patch` 默认需 `writer`；`admin` 拥有全部。
- CORS：`CORS_ORIGINS` 为逗号分隔的白名单域名；生产禁止 `*`。

---

## 2. Orchestrator（:5000）

| 方法 | 路径 | 角色 | 说明 |
|---|---|---|---|
| GET | `/health` | 公开 | 存活探针 |
| GET | `/readyz` | 公开 | 就绪探针，返回 `{status, healthy, plan_version}` |
| GET | `/api/state` | reader | 当前编排状态（设备、订单、计划版本、数据质量、事件流等） |
| POST | `/api/orders` | writer | 人工插单，返回新订单 id |
| POST | `/api/reschedule` | writer | 触发一次强制重排 |
| GET | `/metrics` | 受 `METRICS_ENABLED` 控制 | Prometheus 文本指标（禁用时返回 404） |

**示例**
```bash
curl -s -H "Authorization: Bearer <writer-key>" \
  -X POST http://localhost:5000/api/orders \
  -d '{"product_id":1,"qty":100,"due":120}'
# => {"ok":true,"data":{"order_id":10}}

curl -s http://localhost:5000/readyz
# => {"status":"ready","healthy":true,"plan_version":5}
```

---

## 3. ERP（:5101）

| 方法 | 路径 | 角色 | 说明 |
|---|---|---|---|
| GET | `/health` | 公开 | 存活 |
| GET | `/readyz` | 公开 | 就绪 |
| GET | `/products` | reader | 产品主数据 |
| GET | `/customers` | reader | 客户主数据 |
| GET | `/bom` | reader | 物料清单 |
| GET | `/orders` | reader | 订单列表 |
| GET | `/orders/(?P<id>\d+)` | reader | 单订单详情 |
| POST | `/orders` | writer | 创建订单 |
| GET | `/snapshot` | reader | 给编排器聚合用的快照 |

---

## 4. WMS（:5102）

| 方法 | 路径 | 角色 | 说明 |
|---|---|---|---|
| GET | `/health` | 公开 | 存活 |
| GET | `/readyz` | 公开 | 就绪 |
| GET | `/materials` | reader | 物料主数据 |
| GET | `/inventory` | reader | 库存列表 |
| GET | `/inventory/(?P<id>\d+)/txn` | reader | 某物料库存流水 |
| POST | `/inventory/consume` | writer | 发料消耗 |
| GET | `/snapshot` | reader | 给编排器聚合用的快照 |

---

## 5. MES（:5103）

| 方法 | 路径 | 角色 | 说明 |
|---|---|---|---|
| GET | `/health` | 公开 | 存活 |
| GET | `/readyz` | 公开 | 就绪 |
| GET | `/machines` | reader | 设备列表（含状态） |
| GET | `/work_orders` | reader | 工单列表（可带状态过滤） |
| POST | `/work_orders` | writer | 新建工单 |
| POST | `/work_orders/replace_planned` | writer | **原子替换计划**（见下） |
| POST | `/events` | writer | 事件回流 |
| GET | `/events` | reader | 事件列表 |
| GET | `/commit_log` | reader | 计划提交/幂等日志 |
| GET | `/snapshot` | reader | 给编排器聚合用的快照 |

### 5.1 `POST /work_orders/replace_planned`（核心写接口）

请求体：
```json
{
  "idempotency_key": "plan-2026-08-12-001",
  "plan_version": 7,
  "strategy": "BALANCE",
  "frozen_before": 50,
  "assignments": [
    {"order_id": 1, "machine_id": 3, "product_id": 1, "qty": 100,
     "est_min": 120, "start_min": 0, "end_min": 120},
    {"order_id": 2, "machine_id": 5, "product_id": 2, "qty": 50,
     "est_min": 80, "start_min": 10, "end_min": 90}
  ]
}
```
行为：
- 在**单事务**内取消 `plan_version` 旧计划工单、写入新计划工单。
- `idempotency_key` 命中则幂等：不重复插入，返回 `{"created": 0, "idempotent": true}`。
- `frozen_before`：结束时间 `<= frozen_before` 的已存在工单（已下发执行）保留，不被新计划覆盖。
- `est_min` 兼容求解器产出的 `processing_min` 字段。

响应：`{"ok": true, "data": {"created": N, "idempotent": false, "plan_version": 7}}`

---

## 6. 错误码约定

| code | 含义 |
|---|---|
| 400 | 请求体非法 / 参数缺失 |
| 401 | 缺少或无效 API Key |
| 403 | 角色权限不足 |
| 404 | 路由不存在 / 资源不存在 |
| 409 | 幂等冲突 / 状态冲突 |
| 500 | 上游不可达 / 内部错误（编排器捕获后跳过本轮，不中断循环） |

> 上游 REST 调用失败统一抛 `UpstreamError`，编排器捕获后跳过本轮并记日志，等待下一周期重试。
