# 智能排产多 Agent 协作系统 · 开发详解（大白话讲透）

> 本文按"搭系统"的先后顺序，把每一步的**技术要点**和**开发细节**讲清楚。
> 目标读者：想看懂这套系统"为什么这么写、每一块在干什么"的人。不堆术语，用大白话。

---

## 0. 先说总体：这套东西到底由什么组成

整套系统跑在**一个 Python 进程**里，进程内起若干个**后台线程**（守护线程，`daemon=True`，主进程退出它们跟着退出）：

| 线程 | 干啥 | 端口 |
|------|------|------|
| ERP 系统 | 订单/产品/BOM/客户 + REST API | 5101 |
| WMS 系统 | 物料/库存 + REST API | 5102 |
| MES 系统 | 设备/工单/设备事件 + REST API | 5103 |
| 生成器 generator | 持续"造"实时数据（新订单、设备故障、物料消耗） | — |
| 编排器 orchestrator | 采集→汇总→求解→审核→落地，循环跑 | — |
| 看板 dashboard | 托管网页 + 提供看板数据接口 | 5000 |

**三个关键设计决定（先讲清楚，后面才不绕）：**

1. **为什么不用 openclaw 当编排框架？**
   本机装的 openclaw 是"个人 AI 助手网关"（多通道接入，v2026.7.1-2），它**不是**多 Agent 编排框架。所以我们自己用标准库写了一套自包含服务，跟 openclaw 同机共存即可。审核 Agent 若想要更强的语义决策，可以走和 openclaw 同类的大模型 API（见第 7 节）。

2. **为什么纯标准库、零三方依赖？**
   你的要求是"利用本机环境搭测试环境、调通即可"。标准库（`http.server`、`sqlite3`、`urllib`、`threading`、`re`）就能把 HTTP 服务、数据库、并发、JSON 全办了，不用 `pip install` 任何东西，`python run.py` 一键起，最不容易因为环境问题调不通。

3. **"通过 API 调用"是怎么体现的？**
   三套系统是三个**独立库表 + 独立 HTTP 服务**（5101/5102/5103）。生成器和所有 Agent 一律通过 `api.get/post/patch(...)` 去调它们的 REST 接口，**谁都不直接读对方的数据库**。这就是你要的"各自建立本地数据库表、通过 API 调用来实现"。

---

## 第 1 步：基础骨架（让后面所有模块能跑起来的"脚手架"）

### 1.1 config.py —— 全局配置中心
- **端口**：`ERP_PORT=5101 / WMS_PORT=5102 / MES_PORT=5103 / ORCH_PORT=5000`，外加 `ERP_URL` 等基础地址（Agent 靠这个拼 URL）。
- **仿真时钟比例**：`SIM_MIN_PER_SEC = 2.0`。含义：**现实里过 1 秒 = 仿真生产时间过 2 分钟**。
  - 为什么要有这个？真实工厂排产看的是"几天"的变化，你不可能真等几天演示。把这个比例调大，几秒就能看完一整天的排产动态。
- **可选云 LLM**：`LLM_API_KEY / LLM_BASE_URL / LLM_MODEL` 三个环境变量，默认留空（系统完全离线可跑）。这是第 7 节的重点。

### 1.2 simclock.py —— 仿真时钟（"虚拟生产时间"）
- 起点：`SIM_START_HOUR=8`，即仿真时间从 **08:00** 开始。
- `now_min()`：返回"从起点算起了多少仿真分钟" = `(真实流逝秒) × 2`。
- `now_abs()`：绝对分钟 = `480（08:00）+ now_min()`，例如 8 点过 30 仿真分钟 = 510。
- `fmt(min)`：把绝对分钟格式化成 `HH:MM`，超过一天显示 `D2 09:30` 这种带天数的样子。
- `from_now(delta)`：给"相对现在 +N 分钟"用。
- **开发细节**：所有"时间"都用这个仿真分钟存库、比较、画图。真实 `time.time()` 只在内部用，对外一律是仿真分钟——这样看板的甘特图、交期、工期都自洽。

### 1.3 db.py —— SQLite 连接辅助
- `connect(path)` 每调一次新建一个连接（`check_same_thread=False`，因为多个线程都会访问同一库）。
- 开了两个关键 PRAGMA：
  - `busy_timeout=30000`：某个线程正在写、另一个线程来读/写时，最多等 30 秒而不是立刻报错。
  - `journal_mode=WAL`（Write-Ahead Logging）：读写可以并发，不会"写的时候读被锁死"。
- **这就是多线程并发访问同一 SQLite 文件不卡死、不报 `database is locked` 的关键。**

### 1.4 http_util.py —— 自己写的"迷你 Web 框架"
这是整套系统通信的地基，值得讲透：
- `Router` 类：用**装饰器**注册路由。
  - `@r.get(r"/orders/(?P<id>\d+)")` 这种写法，路径里的 `(?P<id>\d+)` 是正则捕获组，匹配后把 `id` 作为字典传给处理函数。
  - 支持 `GET/POST/PATCH`，`dispatch()` 按顺序正则匹配，命中就返回 `(函数, 参数)`。
- `Handler`（继承标准库 `BaseHTTPRequestHandler`）：
  - `protocol_version = "HTTP/1.1"` + 正确返回 `Content-Length`——**这俩缺一不可**，否则浏览器/客户端会一直等、连接挂起（这就是调试時に 5000 端口"连接被丢弃"的根因之一，见第 8 节）。
  - `_send()`：统一把 dict 编码成 JSON 返回，并加 `Access-Control-Allow-Origin: *` 等 CORS 头（本地跨端口访问看板不报错）。
  - `do_OPTIONS`：处理浏览器预检请求（插单表单 POST 前浏览器会先发 OPTIONS）。
  - **每个系统用独立的 `Router` 实例**，绑定到各自的 `ThreadingHTTPServer`，从根本上避免"路由串台"。
- `run_server(port, router, name)`：起一个多线程 HTTP 服务，死等请求。

### 1.5 api.py —— HTTP 客户端（生成器和 Agent 用它去调三套系统）
- 封装 `get/post/patch`，内部用 `urllib.request` 发 JSON。
- **容错细节**：超时 15 秒；即使对方返回 HTTP 错误（4xx/5xx），也把错误体解析成 dict 返回，**绝不抛异常把调用方搞崩**。
- 意义：某套系统暂时卡了，生成器/编排器只是这次拿到 `{"error":...}`，下一轮还能继续，不会整个循环死掉。

### 1.6 eventlog.py —— 全局事件流（看板"动态事件流"的数据源）
- 模块级列表 `_events` + 一把 `threading.Lock`。
- `push(kind, msg, extra)`：追加一条事件（带真实时间戳）。
- `recent(n)`：取最近 n 条、倒序（最新的在前）。
- 这是**跨线程共享的全局状态**，靠锁保证线程安全。生成器、编排器、各 Agent 都往里塞消息，看板只读它。

---

## 第 2 步：三套企业系统（各自建库表 + 开放 REST API）

> 核心思想：**三套系统互不认识对方**，只认识自己的库表和自己暴露的 API。要联动？通过 API。

### 2.0 catalog.py —— 主数据目录（种子数据，三系统共享的"字典"）
- 所有 id **写死**：`MACHINES`（8 台：3 CNC 加工 + 3 ASSY 装配 + 2 PACK 包装）、`MATERIALS`（8 种物料）、`PRODUCTS`（6 种产品）、`CUSTOMERS`（5 个客户）。
- 每个产品带：`std_min_per_unit`（单件标准工时）、`req_type`（需要哪类设备）、`BOM`（`[(物料id, 单件耗用)]`）。
- **为什么 id 要固定且三系统共用？** 因为 ERP 的订单只存 `product_id`，MES 的工单要存 `machine_id`，WMS 的库存按 `material_id` 存——跨库关联全靠这些固定 id 对得上。

### 2.1 ERP 系统（erp.py，端口 5101）
- **库表**：`customers / products / bom / orders`。`orders` 有 `status` 字段贯穿订单一生：`pending（待排）→ scheduled（已排）→ in_production（在产）→ done（完成）`，还有 `cancelled`。
- `init_db()`：用 `executescript` 建表 + 种子。`_insert_order()` 造订单：交期 = 创建时刻 + 随机 200~720 仿真分钟；优先级随机 `[2,3,3,4,5]`（偏中高，模拟真实订单）。
- **对外 API**（采集 Agent 和编排器都调这些）：
  - `GET /snapshot`：一次性返回 products+bom+customers+orders 全量——**采集 Agent 就靠它**。
  - `GET /orders?status=pending`：查某状态订单。
  - `POST /orders`：插单/新单（看板和生成器都走这条）。
  - `PATCH /orders/<id>`：改订单状态（在产、完成、回退 pending 都由编排器/生成器调）。

### 2.2 WMS 系统（wms.py，端口 5102）
- **库表**：`materials / inventory`。库存以 `material_id` 为主键，存 `qty` 和 `updated_at`。
- **API**：`GET /inventory`、`PATCH /inventory/<id>`（支持 `delta` 增量增减或 `qty` 设绝对值）。
- **开发细节（踩坑）**：种子库存那行一开始写成 `m[2]`（其实是单位字符串 `"kg"`），应该是 `m[3]`（初始数量）。这个 bug 让库存变成字符串/0，后面求解器比较"库存够不够"直接报错。修正后一切正常（见第 8 节）。

### 2.3 MES 系统（mes.py，端口 5103）
- **库表**：
  - `machines`：每台设备有 `status`（idle/busy/maintenance/breakdown）和 `available_from`（"啥时候空闲"的时间戳）。
  - `work_orders`：工单，含 `machine_id / product_id / qty / est_min / start_min / end_min / status`。工单状态：`planned（已排待开工）→ running（在产）→ done（完工）/ cancelled（被重排撤销）`。
  - `machine_events`：设备事件流水（维护、恢复等），用于追溯。
- **API**：`GET /machines`、`GET /work_orders`、`POST /work_orders`（编排器建工单）、`PATCH /work_orders/<id>`（改工单状态）、`PATCH /machines/<id>`（改设备状态+空闲时间）、`POST /events`（记事件）。
- **关键点**：`status` 和 `available_from` 是求解器判断"哪台设备能用、啥时候空出来"的唯一依据。

---

## 第 3 步：实时数据生成器（generator.py）—— "让世界动起来"

一个 `while True` 死循环线程，每 **3 秒** tick 一次。它模拟真实工厂的"数据流"，是排产系统**动态变化**的源头。

- **`advance_work_orders()`（工单被推进）**：
  - 拉所有工单。`planned` 且到了开工时间 → "开工"：按 BOM 扣 WMS 物料 + 设备置 `busy` + ERP 订单置 `in_production`，并记事件。
  - `running` 且到了完工时间 → "完工"：设备回 `idle` + ERP 订单置 `done`，记事件。
  - 这就是"排产方案真正被执行"的模拟：编排器出的方案 → 生成器按仿真时间一点点跑出来。
- **`machine_cycle()`（设备扰动）**：空闲设备有 **10%** 概率进入 `maintenance`（60~180 仿真分钟），到点自动恢复。模拟产线突发维护，是触发重排的重要扰动源。
- **`replenish()`（补料）**：25% 概率给某种物料加库存。模拟采购到货，缓解缺料。
- **`create_new_order()`（来新单）**：每 **8~16 真实秒**写一条新订单进 ERP。这是"实时新订单"的来源，也是插单/重排的核心触发点。
- **约定**：生成器所有写入都走 `api.*`（即 REST API），绝不直连库——和"通过 API 调用实现"的要求一致。
- **解耦思想**：生成器只管"世界在变"，编排器只管"怎么排"，两者不直接通信，只通过数据库间接咬合。好处是任一方挂了不影响另一方。

---

## 第 4 步：多 Agent 协作层（采集 → 汇总 → 求解 → 审核）

这是你要的"多 Agent 协作"的核心。每个 Agent 就是一个**有单一职责的函数/类**，彼此通过数据（dict）传递，不共享内存。

### 4.1 采集 Agent（collector.py）—— "抄表员"
- `CollectorAgent(name, base_url, snapshot_path)`，实例有 `ERP-Collector / WMS-Collector / MES-Collector`。
- `collect()` 就干一件事：`GET {base_url}/snapshot`，给结果打上 `_agent` 标记。
- **大白话**：三个抄表员，各去自己负责的那套系统，把最新一整张表抄回来。

### 4.2 汇总 Agent（aggregator.py）—— "拼图工"
- `aggregate()` 调三个采集 Agent，把异构数据拼成一个**统一的排产上下文 `context`**：
  - `products`（id→产品）、`bom`（产品→物料清单）、`inventory`（物料→库存量）；
  - `machines`、`work_orders`；
  - **`pending_orders`（重点）**：只挑 ERP 里 `status=pending` 的订单，并对每条预计算：
    - `processing_minutes = 数量 × 单件工时`（这单要干多久）；
    - `material_needs = 按 BOM 展开`（这单要哪些料、各多少）；
  - `order_status_count`（各状态订单数）。
- **关键**：`pending_orders` 是后面求解器的**唯一输入**。已经在产/完成的订单不再参与重排——这就是"锁定在产工单"的数据基础。

### 4.3 求解 Agent（solver.py）—— "排班算法"，出多套方案
内置 **4 种策略**，对同一批待排产订单各排一遍，每套都算 KPI：

| 策略 | 排序规则 | 适合场景 |
|------|----------|----------|
| **EDD** | 交期最早优先 | 保交期 |
| **SPT** | 工序最短优先 | 降平均等待 |
| **PRIORITY** | 优先级高优先 | 赶急单 |
| **BALANCE** | 先到先得 + 塞到最闲的设备 | 均衡产线负荷 |

- **核心算法 `_schedule()`**：
  1. 建 `free` 字典：每台"可用设备"（非维护/故障）的 `available_from` 作为初始空闲时间。
  2. 按策略排序订单，逐个分配：
     - 候选设备 = 类型匹配的那几台；
     - 选 `free` 最小的（最早空出来的）那台；
     - `start = max(设备空闲, 现在)`，`end = start + 工时`；
     - 分配同时扣库存（不够就 `shortages += 1`）；
     - 记录一条 assignment（订单→设备→起止时间）。
  3. 算 **KPI**：
     - `makespan` 总工期 = 最晚完工 − 最早开工；
     - `on_time_rate` 准交率 = 准交单数 / 总单数（完工 ≤ 交期算准交）；
     - `utilization` 利用率 = 总工时 / (在用设备数 × 工期)；
     - `shortages` 缺料次数、`orders` 单数。
  4. **加权评分**：`score = 100×准交率 + 20×利用率 − 15×缺料 − 0.02×工期`。
     - 设计意图：以"准时交付"为主，兼顾设备利用率，惩罚缺料和超长工期。
- `solve()` 返回 4 套 `plans`，每套含 `strategy / assignments / kpis / score`。
- **大白话**：求解器像排班主管，同一堆活用四种排法各排一遍，每种都打个分。

### 4.4 审核 Agent（audit.py）—— "拍板的"
- `decide()`：在 4 套里选 `score` 最高的当 `chosen`（选定方案）。
- **`_rule_rationale()`（规则生成决策理由）**：用中文讲清"为什么选它、准交率多少、次优方案是谁"——完全离线、可解释、可复现。
- **`_llm_opinion()`（可选云端 LLM 评审）**：
  - 只有配了 `LLM_API_KEY` 才调；按 OpenAI 兼容协议 `POST /chat/completions`，把 4 套方案的 KPI 喂给大模型，请它用 2~3 句中文点评"准时交付 vs 产线负荷的权衡"。
  - **关键约束**：大模型的话只作为决策理由的**补充**附在后面，**最终取舍仍以量化评分 `score` 为准**。这样保证结果可复现、不黑箱——大模型只是"解释者"，不是"决策者"。

---

## 第 5 步：编排中枢（orchestrator.py）—— "总指挥"

单例 `ORCH`，把所有 Agent 串成闭环，并负责"把方案落到系统里 + 支持插单重排"。

- **`_signature()`（是否要重排的判断）**：
  - 签名 = `(待排产订单 id 集合, 设备状态集合)`。
  - **只有这两者变了才重排**，否则每 3 秒无脑重排既浪费又会让甘特图乱抖。
- **`_commit()`（方案落地）**：
  1. 先把旧的 `planned` 工单撤销（MES 置 `cancelled` + ERP 订单回 `pending`）；
  2. 按 `chosen.assignments` 在 MES 建 `planned` 工单，ERP 订单置 `scheduled`。
  - 这就是"排产方案变成车间可执行工单"的瞬间。
- **`_resolve()`**：`solve → decide → commit → 存 decision + 更新 last_sig`。
- **`_build_state()`（给看板造数据）**：
  - **重要开发细节（踩坑）**：一开始 KPI 卡片是从"待排产订单的方案"取的，结果订单一排完，KPI 全变 0。修正为算 **`schedule_kpis`**——基于"已排程+在产"的实际工单算实时 KPI（准交率、利用率、工期）。这样看板头部数字始终有含义。
  - `decision` 的读写用 `self.lock` 保护（多线程共享状态）。
- **`loop()`（主循环）**：
  - `aggregate` → 算签名 → 若变了**且有待排产订单**就 `_resolve` → 每轮都 `_build_state` 刷新看板；
  - 等 `reschedule_event`（最多 3 秒超时）再下一轮。
- **`insert_order()`（插单/新单）**：写 ERP 订单 + 置 `reschedule_event` → **立即触发一次重排**（不等 3 秒）。
- **`force_reschedule()`（强制重排）**：看板"强制重排"按钮调用。
- **关键守卫（踩坑）**：当"没有待排产订单"时，**绝不调用 `_resolve`**，否则会把已提交的 `planned` 工单误删、清空在产计划。用 `else` 分支"只更新签名、不重排"修掉。

---

## 第 6 步：统一智能排产看板（dashboard.py + static/dashboard.html）

### 6.1 服务端 dashboard.py（端口 5000）
- `Handler.html_file = HTML_PATH`：对 `/`、`/index.html`、`/dashboard.html` 直接返回网页文件（do_GET 里判断）。
- API：
  - `GET /api/health`：健康检查；
  - `GET /api/state`：返回 `ORCH.state`（看板全部数据都在这一个接口里）；
  - `POST /api/orders`：插单（→ `ORCH.insert_order`）；
  - `POST /api/reschedule`：强制重排。

### 6.2 前端 dashboard.html（纯原生 JS，零框架、零构建）
- **布局**：三栏。左=设备状态 + 订单队列；中=排产甘特图 + 多方案对比/审核决策；右=插单表单 + 动态事件流。顶部一排 KPI 卡片（待排产/在产/完成/已排程/准交率/利用率/缺料/工期）。
- **实时监控怎么做的**：`setInterval(poll, 1500)`——每 **1.5 秒** `fetch('/api/state')` 拉一次全量状态，重绘各区块。**没用 WebSocket**，因为测试环境简单轮询足够稳。
- **甘特图怎么画的**：每台设备一条横向泳道；每个工单是一个色块，`left` 和 `width` 按"仿真时间占整个时间轴的比例"算（蓝=计划、绿=在产、灰=完成），再加一条红色竖线 `nowline` 表示当前仿真时刻。时间轴底下画 6 个刻度。
- **插单交互**：表单选产品/数量/优先级/交期 → `POST /api/orders` → 后端插单并触发重排 → 下次轮询看板自动更新（甘特图多出一条、事件流多一条"插单"）。
- **多方案对比**：把 `decision.candidates` 画成卡片，选定方案加蓝边高亮，下面贴审核 Agent 的决策理由（含可选的大模型评审）。

---

## 第 7 步：必要条件清单（你要的那份）

**结论先行：本系统可完全离线运行，启动不需要任何额外信息。**

### 必备（已自带）
- 本机 Python 3.13（已验证）；`G:\workbuddy\workspace\multiagent` 项目目录。
- 启动命令：`python run.py`。

### 可选：接入云端 LLM（仅用于审核 Agent 的自然语言评审）
设三个环境变量后重启即可（OpenAI 兼容接口，如 DeepSeek、通义、GLM 等）：
```
LLM_API_KEY=sk-xxx
LLM_BASE_URL=https://api.deepseek.com/v1   # 或不填，默认 OpenAI
LLM_MODEL=deepseek-chat
```
- 注意：**最终排产取舍仍由量化评分决定**，LLM 只补充解释，不影响结果可复现性。

### 接真实系统（替换数据源）
- 把各采集 Agent 的 `base_url` 指向真实 ERP/WMS/MES 的 API，或改写 `aggregate()` 里的拉取逻辑；当前 `snapshot` 是一次性全量接口，真实系统可换成增量/分页。

### 本次按你要求**未做**（生产级才需要）
- 高可用、性能弹性、安全鉴权/访问隔离、消息队列持久化、分布式部署、真实排产约束（模具/换线/人员班次）等。测试环境用单机单进程 + SQLite + 内存事件流即可。

---

## 第 8 步：开发调试踩坑实录（最有价值的"细节"）

调通过程中真实修掉的 6 个坑，逐个说清根因：

1. **WMS 库存种子字段用错**（`wms.py`）
   - 现象：求解器比较库存时报 `TypeError: '>' not supported between str and float`。
   - 根因：种子写成 `(m[0], m[2], t)`，`m[2]` 是单位 `"kg"`，应该是 `m[3]`（初始数量）。
   - 修法：改成 `(m[0], m[3], t)`。

2. **审核理由引用了不存在的字段**（`audit.py`，两处）
   - 现象：`k['score']` 报错，`k` 是 kpis 字典，而 `score` 在 plan 顶层。
   - 修法：改成 `chosen['score']` 和 `runner['score']`。

3. **Router 一开始不是装饰器**（`http_util.py`）
   - 现象：5000 端口所有请求"连接被立即丢弃"。
   - 根因：早期 `get/post` 是普通方法而非返回装饰器的闭包，路由根本没注册上。
   - 修法：改成 `_dec()` 闭包装饰器，`get/post/patch` 返回它。

4. **Dashboard 自定义 Handler 子类吞连接**（`http_util.py` / `dashboard.py`）
   - 现象：5101~5103 正常，唯独 5000 一访问就断。
   - 根因：早期给 5000 写了个 `DashHandler` 子类，覆盖了 `do_GET` 却没正确返回响应体。
   - 修法：删掉子类，统一用基类 `Handler` + `Handler.html_file` 开关返回 HTML。配合 HTTP/1.1 + 正确 Content-Length，连接才稳。

5. **无待排产订单时误删已提交工单**（`orchestrator.py`）
   - 现象：设备状态变化触发重排、但恰好没有待排订单时，`_commit` 把已在产的 `planned` 工单全 cancel、又重建 0 个，活计划被清空。
   - 修法：`loop()` 里加守卫——`if ctx["pending_orders"]:` 才 `_resolve`，否则只更新 `last_sig` 不重排。

6. **KPI 卡片排完就全 0**（`orchestrator.py` / `dashboard.html`）
   - 现象：订单都排完后，头部 KPI（准交率/利用率/工期）显示 0 或 `-`。
   - 根因：KPI 从"待排产订单的方案"取，待排为 0 自然没数。
   - 修法：`_build_state()` 改算 `schedule_kpis`——基于"已排程+在产"的实际工单实时计算，看板头部始终有意义。

---

## 附：一次完整的数据流（把上面串起来）

```
[生成器] 每8~16秒写新订单到 ERP(5101)
        ↓ (订单 status=pending)
[编排器 loop] 每3秒：
  采集Agent → GET ERP/WMS/MES 的 /snapshot
  汇总Agent → 拼出 pending_orders（算工时、展BOM）
  求解Agent → EDD/SPT/PRIORITY/BALANCE 各排一遍，算KPI+评分
  审核Agent → 选 score 最高的，生成决策理由（可选调LLM）
  落地      → MES 建 planned 工单，ERP 订单置 scheduled
        ↓
[生成器] 按仿真时间推进工单：planned→running(扣料/设备忙)→done(设备闲)
[设备] 偶发 maintenance→恢复（扰动，触发下次重排）
        ↓
[看板 5000] 每1.5秒轮询 /api/state，重绘甘特图/KPI/事件流
        ↑ 用户点"插单" → POST /api/orders → 置重排事件 → 下一轮立即重排
```

**一句话总结**：三套独立系统通过 API 吐数据 → 四个 Agent 各管一摊（抄表/拼图/排班/拍板）→ 编排器把方案落成工单并守住在产计划 → 生成器按虚拟时间把计划跑出来 → 看板实时画出来，插单即触发重排。全程纯标准库、单机单进程、可离线。
