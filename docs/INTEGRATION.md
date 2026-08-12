# 真实系统对接（Integration）

> 系统通过**适配器（Adapter）**抽象隔离数据来源。演示用模拟器，生产接真实企业系统只需切换 `DATA_SOURCE` 并实现适配器。
> API 契约见 `API.md`，鉴权见 `SECURITY.md`。

---

## 1. 两种数据源

| `DATA_SOURCE` | 含义 | 适用 |
|---|---|---|
| `simulator` | 内置 `app/adapters/simulator.py`，三系统各自持库并由 `generator` 驱动事件 | 开发、演示、压测 |
| `rest` | 内置 `app/adapters/rest.py`，经 HTTP 调真实 ERP/WMS/MES（或中台网关） | 生产对接 |

切换方式（环境变量，全量可配）：
```bash
DATA_SOURCE=rest
UPSTREAM_ERP_URL=http://erp.internal:8080
UPSTREAM_WMS_URL=http://wms.internal:8080
UPSTREAM_MES_URL=http://mes.internal:8080
UPSTREAM_AUTH_HEADER=Authorization      # 默认
UPSTREAM_AUTH_VALUE=Bearer <真实令牌>
UPSTREAM_TIMEOUT_S=10
UPSTREAM_RETRIES=2
UPSTREAM_BACKOFF_S=0.5
UPSTREAM_VERIFY_TLS=true
```

---

## 2. 统一数据契约（核心抽象）

无论来源，三系统快照必须归一化为 `AggregatedContext`（`app/adapters/base.py`）后，排产内核才消费：

```python
@dataclass
class AggregatedContext:
    now: float
    products: Dict[int, dict]
    bom: Dict[int, List[tuple]]
    inventory: Dict[int, float]
    machines: List[dict]
    work_orders: List[dict]
    orders: List[dict]
    pending_orders: List[dict]
    order_status_count: Dict[str, int]
    pending_count: int
    data_quality: float = 1.0
    quality_issues: List[str] = field(default_factory=list)
```

适配器协议（需实现的方法）：
```python
class ErpAdapter(Protocol):
    def snapshot(self) -> dict: ...
    def create_order(self, payload: dict) -> dict: ...
    def batch_update_order_status(self, items, *, actor, reason) -> dict: ...

class WmsAdapter(Protocol):
    def snapshot(self) -> dict: ...
    def consume(self, items, *, ref_id, actor) -> dict: ...
    def adjust(self, material_id, delta, *, reason, actor) -> dict: ...

class MesAdapter(Protocol):
    def snapshot(self) -> dict: ...
    def replace_planned(self, payload) -> dict: ...
    def create_event(self, payload) -> dict: ...
    def batch_update_machines(self, items) -> dict: ...
    def batch_update_work_orders(self, items) -> dict: ...
```

> 排产内核只认 `AggregatedContext`，对"数据来自模拟器还是真实系统"完全无感知。这是可切换的关键。

---

## 3. 对接真实系统的三种路径

### 路径 A：企业系统本身提供兼容 REST（最省事）
让真实 ERP/WMS/MES 暴露与 `API.md` 一致的路由（`/snapshot`、`/orders`、`/inventory`、`/work_orders/replace_planned` 等），直接将 `UPSTREAM_*_URL` 指向它们。

### 路径 B：经中台/ESB 网关（常见）
真实系统接口不标准时，在中台侧做一层适配，对编排器暴露标准契约接口；`UPSTREAM_AUTH_VALUE` 携带网关令牌。

### 路径 C：自定义适配器（深度集成）
在 `app/adapters/` 下新增模块实现上述协议（read 侧拉取并归一化，write 侧调用企业 SDK/消息队列），在 `app/adapters/__init__.py` 注册，`DATA_SOURCE` 指向你的标识。无需改动排产内核。

---

## 4. 数据质量与降级

- 聚合时若某系统快照缺失/字段不全，`data_quality` 评分下降并在 `quality_issues` 记录。
- 当 `data_quality < SCHED_MIN_DATA_QUALITY` 时，编排器本轮跳过下发，仅记日志，避免基于脏数据排产。
- 上游调用失败统一抛 `UpstreamError`，编排器捕获后**跳过本轮**并等待下一周期重试（不中断主循环、不丢状态）。

---

## 5. 字段契约一致性（易错点）

- 求解器产出的工单字段为 `processing_min`，MES `replace_planned` 落库列名为 `est_min`，代码已兼容两者（`item.get("est_min", item.get("processing_min", 0))`）。若你自定义适配器，请保证至少提供其一。
- `idempotency_key`：每次计划下发必带，保证重放安全。
- `frozen_before`：已下发执行（`end_min <= frozen_before`）的工单在重排时被保留，防止覆盖在制工单。

---

## 6. 联调自检清单

- [ ] `DATA_SOURCE=rest` 后 `/readyz` 返回 `ready`（说明三系统快照均可用）。
- [ ] `data_quality` 接近 1.0；若有 `quality_issues` 先消项。
- [ ] 人工插单经 ERP 适配器落到真实订单系统；排产结果经 MES 适配器回写真实 MES。
- [ ] 拔掉某上游网络，观察编排器进入"跳过本轮 + 重试"而非崩溃（看日志 `UpstreamError`）。
