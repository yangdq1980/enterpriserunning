# 快速开始：初始化与运行

本文给出从零到可运行（含生产部署）的完整初始化与运行步骤。
系统基于纯 Python 标准库实现，零三方依赖；配置全部环境变量化。

---

## 1. 环境前提

| 项 | 要求 |
|---|---|
| Python | ≥ 3.10（开发验证 3.13），**仅需标准库**，无需 `pip install` |
| 运行时 | Linux / Windows（win32）/ macOS 均可 |
| 数据库 | 默认 SQLite（零配置）；可选 PostgreSQL（`DB_BACKEND=postgres`） |
| 部署形态 | 可选 Docker / Kubernetes / systemd |
| Git | 仅用于获取代码与共享（非运行依赖） |

---

## 2. 获取代码

```bash
git clone <your-org/smart-scheduling> smart-scheduling
cd smart-scheduling
```

本地已有代码则直接进入项目根目录即可：

```bash
cd G:/workbuddy/workspace/multiagent
```

---

## 3. 配置（可选，开发/演示可零配置）

所有配置均为环境变量。开发环境（`APP_ENV=dev`）默认值已可直接运行：

```bash
python run.py        # 零配置即可启动（本地回环、关闭鉴权、启用模拟器）
```

生产部署必须通过环境变量显式覆盖以下关键项（详见 `docs/部署与运维.md`）：

| 变量 | 含义 | 默认值（dev / prod） |
|---|---|---|
| `APP_ENV` | 运行环境 | `dev` / `prod` |
| `BIND_HOST` | 监听地址 | `127.0.0.1` / `0.0.0.0` |
| `SQLITE_DIR` | SQLite 数据目录 | `./data` |
| `DB_BACKEND` | 数据库后端 | `sqlite`（可选 `postgres`） |
| `ERP_PORT` / `WMS_PORT` / `MES_PORT` / `ORCH_PORT` | 各服务端口 | `5101` / `5102` / `5103` / `5000` |
| `AUTH_ENABLED` | 是否启用 API Key 鉴权 | `dev=false` / `prod=true`（强制） |
| `API_KEYS` | `key:role` 逗号列表 | 空（dev） |
| `CORS_ORIGINS` | 跨域白名单 | `*`(dev) / 必填(prod) |
| `DATA_SOURCE` | `simulator` 演示 / `rest` 接真实系统 | `simulator` |
| `SIM_ENABLED` | 是否启用实时数据生成器 | `dev=true` / `prod=false` |
| `METRICS_ENABLED` | 是否暴露 `/metrics` | `true` |
| `ERP_URL` / `WMS_URL` / `MES_URL` | 上游系统地址（角色拆分时） | 本地回环对应端口 |

查看生效配置（敏感值脱敏）：

```bash
python run.py --print-config
python -m app.cli config
```

---

## 4. 初始化数据库

**迁移在进程启动时自动执行，无需手动建库。** 启动时 `run.py` 会调用幂等的
`migrate_all()`，按版本号建表（`CREATE TABLE IF NOT EXISTS`），已应用版本记录在
`schema_migrations` 表中，重复启动不会重复执行，也**绝不会清空业务数据**。

如需在启动前单独初始化（CI / 运维 / 排障），使用运维命令行：

```bash
python -m app.cli migrate      # 将全部逻辑库迁移至最新版本（幂等）
python -m app.cli check-db     # 校验迁移状态，全部达标退出码 0
python -m app.cli seed         # 仅为空表灌入演示主数据（已存在数据不受影响）
```

> ⚠️ 强制清库仅用于测试：`DB_RESET_ON_START=true`，生产环境配置校验会直接拒绝。

---

## 5. 运行

### 5.1 单进程（最快，开发 / 演示 / 容器默认）

一个进程拉起 ERP/WMS/MES 三个系统服务 + 编排循环 + 看板：

```bash
python run.py              # 等价于 python run.py --role all
```

启动后：
- ERP / WMS / MES 分别监听 `5101` / `5102` / `5103`
- 编排器看板监听 `5000`（浏览器打开 `http://localhost:5000`）

### 5.2 角色拆分（多进程 / 多机，生产推荐）

将三套系统与编排器拆为独立进程，编排器通过 `ERP_URL/WMS_URL/MES_URL` 指向它们：

```bash
# 终端 1、2、3：三套系统
python run.py --role erp
python run.py --role wms
python run.py --role mes

# 终端 4：编排器（会自动等待三系统端口就绪后启动循环）
python run.py --role orchestrator
```

对应环境变量示例（编排器侧）：

```bash
export ERP_URL=http://erp-host:5101
export WMS_URL=http://wms-host:5102
export MES_URL=http://mes-host:5103
export DATA_SOURCE=rest        # 接真实企业系统时
python run.py --role orchestrator
```

### 5.3 Docker Compose

```bash
docker compose up -d --build
```

- 自动构建镜像、以 `erp`/`wms`/`mes`/`orchestrator` 四角色拆分启动
- 共享 `sched-data` 卷，每个服务含 `/readyz` 健康检查
- 看板：`http://localhost:5000`

覆盖默认配置（示例）：

```bash
APP_ENV=prod API_KEYS="k1:reader,k2:writer" CORS_ORIGINS="https://dash.example.com" \
  docker compose up -d
```

### 5.4 Kubernetes

```bash
kubectl apply -f deploy/k8s/00-namespace.yaml
kubectl apply -f deploy/k8s/01-configmap.yaml
kubectl apply -f deploy/k8s/02-secret.yaml        # 先用占位 Secret，生产替换为真实密钥
kubectl apply -f deploy/k8s/10-erp.yaml \
             deploy/k8s/11-wms.yaml \
             deploy/k8s/12-mes.yaml \
             deploy/k8s/13-orchestrator.yaml
```

清单已含就绪/存活探针、资源限制、非 root 安全上下文，ConfigMap/Secret 通过 `envFrom` 注入。

### 5.5 systemd（物理机 / 虚拟机长期运行）

```bash
# 复制并编辑环境变量文件
cp deploy/systemd/orchestrator.env.example /etc/smart-scheduling/orchestrator.env
# 按需修改其中的 APP_ENV / API_KEYS / 上游地址等

# 以实例化单元方式启用（@ 后为角色名）
systemctl daemon-reload
systemctl enable --now smart-scheduling@orchestrator
systemctl enable --now smart-scheduling@erp
# ... 其余角色同理
```

---

## 6. 验证

健康检查与监控端点（均无需鉴权，供探针 / Prometheus 拉取）：

```bash
# 编排器 / 看板（5000）
curl -s http://localhost:5000/readyz      # {"status":"ready",...}
curl -s http://localhost:5000/health      # {"status":"ok",...}
curl -s http://localhost:5000/metrics     # Prometheus 文本指标

# 三套系统
curl -s http://localhost:5101/readyz
curl -s http://localhost:5102/readyz
curl -s http://localhost:5103/readyz
```

看板：浏览器打开 `http://localhost:5000/`，可查看设备状态、订单队列、甘特图、多方案对比与实时事件流。

---

## 7. 停止

```bash
# 单进程 / 角色拆分：Ctrl+C 或发送 SIGTERM，进程优雅停机（停接收新连接 + 停后台线程）
kill -TERM <pid>

# Docker Compose
docker compose down

# Kubernetes
kubectl delete -f deploy/k8s/

# systemd
systemctl stop smart-scheduling@orchestrator
```

---

## 8. 常见排错

| 现象 | 原因 / 处理 |
|---|---|
| 启动即 `端口绑定失败` | 端口被占用（含上一次未退出的陈旧进程）；换端口或 `kill` 占用进程 |
| 生产启动报配置校验失败 | 生产强制要求 `AUTH_ENABLED=true`、CORS 非 `*`、`SIM_ENABLED=false`；补齐后重试 |
| `DATA_SOURCE=rest` 后编排器空转 | `UPSTREAM_ERP_URL/WMS_URL/MES_URL` 未指向真实系统；检查网络与上游健康 |
| 数据库写入失败 | `SQLITE_DIR` 不可写或无权限；PostgreSQL 场景检查连接串与 `schema_migrations` 建表权限 |
| 想确认当前生效配置 | `python run.py --print-config` 或 `python -m app.cli config` |
| 想确认迁移是否完整 | `python -m app.cli check-db`（全部达标退出码 0） |

### 8.1 `database is locked` / `attempt to write a readonly database`

**成因**：SQLite 默认采用 `journal_mode=DELETE`（崩溃后由 SQLite 自动回滚，不留持久锁）。
若某个 `python run.py` 进程被强杀（会话结束、任务管理器结束、容器被 SIGKILL）且仍持有
`*.db` 的写锁，后续进程打开同一库时会因无法取得写锁而报上述错误（Windows 强制锁定下更常见）。

**两种解法（任选其一）**：

1. **结束遗留进程**（推荐，保留原数据目录）：
   - 任务管理器结束所有 `python.exe`；或在 PowerShell 中仅结束含 `run.py` 的进程：
     ```powershell
     Get-CimInstance Win32_Process -Filter "CommandLine LIKE '%run.py%'" |
       ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
     ```
   - 结束后 `python run.py` 即可正常启动（DELETE 模式自动回滚遗留事务）。

2. **改用独立数据目录**（零风险，适合快速验证）：
   ```bash
   SQLITE_DIR=./data2 python run.py
   ```
   新目录无锁、立即可运行；原 `./data` 可在确认无进程占用后删除。

> **说明**：代码已将默认日志模式从 `WAL` 改为 `DELETE`，使"进程被强杀"不再产生持久 `-wal`
> 锁，从而避免该类故障复发。如需更高并发读可设 `SQLITE_JOURNAL_MODE=WAL`；多进程共享同一
> SQLite 文件时，请确保同一库只由一个角色写入（见第 5 节角色拆分）。

---

## 9. 下一步

- 接真实企业系统：`DATA_SOURCE=rest` + `UPSTREAM_*_URL`（见 `docs/真实系统对接.md`）
- API 契约与鉴权：`docs/API.md` / `docs/安全.md`
- 架构与决策记录：`docs/adr/`
- 设计总览与优化过程：`README.md` / `DEV_GUIDE.md`
