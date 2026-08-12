# 工业制造业智能排产 · 多 Agent 协作系统（本地测试环境）

基于本机 openclaw 所在的本地环境搭建，用纯 Python 标准库实现，零三方依赖，一键启动即可演示。
模拟 ERP / WMS / MES 三套企业系统，由各 Agent 通过 REST API 实时采集、汇总、求解、审核，
并由统一看板实时监控与处理插单/新单。

## 架构

```
┌──────────────┐  REST API  ┌──────────────┐
│   ERP 系统    │◀──────────▶│ ERP采集Agent  │
│ (SQLite:5101)│            └──────┬───────┘
├──────────────┤                   │
│   WMS 系统    │◀──────────▶ 汇总Agent ──▶ 求解Agent(多策略) ──▶ 审核Agent(决策)
│ (SQLite:5102)│   REST API         │            EDD/SPT/PRIORITY/BALANCE       │
├──────────────┤                   │                                         │
│   MES 系统    │◀──────────▶ 落地到MES(工单)/ERP(订单状态) ◀──────────┘
│ (SQLite:5103)│
└──────────────┘
       ▲ 实时数据生成器(模拟企业实时数据：新订单/设备维护/物料消耗)
  编排Agent(中枢, 端口5000)：循环驱动上述流程，支持插单/新单触发重排
  看板(端口5000 /)：设备状态、订单队列、甘特图、多方案对比、审核理由、动态事件流
```

### Agent 清单
| Agent | 职责 |
|---|---|
| ERP/WMS/MES 采集 Agent | 各自通过 REST API 拉取本系统实时快照 |
| 汇总 Agent | 聚合三系统异构数据为统一排产上下文 |
| 求解 Agent | 内置 EDD / SPT / PRIORITY / BALANCE 四种策略，生成多套候选方案并算 KPI |
| 审核 Agent | 加权评分选优并给出决策理由（可选调用云端 LLM 做语义评审） |
| 编排 Agent | 中枢循环，落地方案、锁定在产工单、支持插单/新单触发重排、提供看板数据 |

## 运行

```bash
cd G:\workbuddy\workspace\multiagent
python run.py
```

启动后访问：
- 排产看板： http://127.0.0.1:5000
- ERP API：  http://127.0.0.1:5101  （如 /orders、/products、/snapshot）
- WMS API：  http://127.0.0.1:5102  （如 /inventory、/snapshot）
- MES API：  http://127.0.0.1:5103  （如 /machines、/work_orders、/snapshot）

## 使用看板
1. 看板每 1.5 秒轮询刷新，展示仿真时钟、KPI、设备状态、订单队列、实时甘特图、多方案对比与审核理由、动态事件流。
2. **插单/新单**：在右侧表单选择产品、数量、优先级、可选交付期，点击「提交插单」→ 触发即时重排，甘特图与方案对比随之更新。
3. **强制重排**：点击「强制重排」立即重新求解（模拟设备维护/恢复等变化后的重排）。
4. 实时数据生成器会持续产生新订单、偶发设备维护、按 BOM 消耗物料，可观察排产动态变化。

## 数据模型（要点）
- ERP：customers / products(std_min_per_unit, req_type) / bom / orders(status: pending→scheduled→in_production→done)
- WMS：materials / inventory(qty, updated_at)
- MES：machines(idle/busy/maintenance/breakdown, available_from) / work_orders(planned/running/done/cancelled) / machine_events
- 设备类型：CNC(加工) / ASSY(装配) / PACK(包装)，产品按 req_type 匹配对应设备类型排产。

## 评分与决策
`score = 100×准交率 + 20×设备利用率 − 15×缺料次数 − 0.02×总工期`（下限0），取最高分方案为最终排产。
在产工单（running/done）不参与重排，只有待排产订单随新单/设备变化重排。

## 文件结构
```
config.py / simclock.py / db.py / http_util.py / api.py / eventlog.py / catalog.py
systems/erp.py  systems/wms.py  systems/mes.py      # 三套系统：建库+API
generator.py                                 # 实时数据生成器
agents/collector.py agents/aggregator.py agents/solver.py agents/audit.py  # 多Agent
orchestrator.py                              # 编排中枢 + 看板API
dashboard.py  static/dashboard.html          # 看板
run.py                                       # 入口
PREREQUISITES.md                             # 必要条件清单（含云端LLM）
```

## 必要条件
见 `PREREQUISITES.md`：本系统可完全离线运行；若要启用云端 LLM 评审，仅需提供
`LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL` 三个环境变量（详见该文档 C-1）。
