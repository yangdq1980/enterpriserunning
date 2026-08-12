# 部署操作（Deployment）

> 部署产物位于仓库 `deploy/` 与根目录 `Dockerfile` / `docker-compose.yml` / `.github/workflows/ci.yml`。
> 快速单机验证见 `QUICKSTART.md`；运维见 `OPERATIONS.md`；安全见 `SECURITY.md`。

---

## 1. 形态一览

| 形态 | 适用 | 产物 |
|---|---|---|
| 单进程 | 开发/演示 | `python run.py`（等价于 `--role all`） |
| 角色拆分（进程/容器/主机） | 生产推荐 | `python run.py --role erp\|wms\|mes\|orchestrator` |
| Docker Compose | 单机多服务 | `docker-compose.yml` |
| Kubernetes | 生产集群 | `deploy/k8s/*.yaml` |
| systemd | 裸机/VM | `deploy/systemd/smart-scheduling@.service` |
| Nginx 反代 | HTTPS 卸载/限流 | `deploy/nginx/smart-scheduling.conf` |

---

## 2. Docker / Compose（单机）

```bash
# 构建镜像（python:3.13-slim，非 root）
docker compose build

# 启动四服务（erp/wms/mes/orchestrator），共享 sched-data 卷，带 healthcheck
docker compose up -d

# 看板：http://localhost:5000
# 停止：docker compose down
```

`docker-compose.yml` 关键约定：
- 四服务均 `AUTH_ENABLED=true`、占位 `API_KEYS` —— **上线前必须替换为真实密钥**（用 env_file 或 `docker secret`）。
- 编排器经 `ERP_URL/WMS_URL/MES_URL` 指向三服务（compose 网络内）。
- 每个服务声明 `healthcheck`（探测 `/health`），依赖顺序 `erp/wms/mes → orchestrator`。

---

## 3. Kubernetes（集群）

```bash
kubectl apply -f deploy/k8s/00-namespace.yaml
kubectl apply -f deploy/k8s/01-configmap.yaml
kubectl apply -f deploy/k8s/02-secret.yaml      # 仅占位！先 kubectl create secret 注入真实值
kubectl apply -f deploy/k8s/10-erp.yaml
kubectl apply -f deploy/k8s/11-wms.yaml
kubectl apply -f deploy/k8s/12-mes.yaml
kubectl apply -f deploy/k8s/13-orchestrator.yaml
```

清单特性：
- 命名空间 `smart-scheduling`，ConfigMap 承载非敏感配置，Secret 承载 `API_KEYS` 等。
- 每个 Deployment 含 `/health` 就绪与存活探针、`resources` 限制、非 root 安全上下文（`runAsNonRoot`、`readOnlyRootFilesystem` 视情况）。
- 编排器经 `ERP_URL/WMS_URL/MES_URL` 指向 Service（ClusterIP）。
- 真实密钥：用 `kubectl create secret generic ss-secrets --from-literal=API_KEYS=...` 覆盖 `02-secret.yaml` 占位，或改用 Sealed Secrets / External Secrets。

---

## 4. systemd（裸机/VM）

```bash
# 1) 准备环境文件（复制并编辑）
cp deploy/systemd/orchestrator.env.example /etc/smart-scheduling/orchestrator.env
vim /etc/smart-scheduling/orchestrator.env   # 填 API_KEYS / 上游 URL / 端口

# 2) 安装实例化单元
cp deploy/systemd/smart-scheduling@.service /etc/systemd/system/
systemctl daemon-reload

# 3) 按需启用各角色（可分布到不同主机）
systemctl enable --now smart-scheduling@orchestrator
systemctl enable --now smart-scheduling@erp
systemctl enable --now smart-scheduling@wms
systemctl enable --now smart-scheduling@mes
```

单元为**实例化服务** `smart-scheduling@<role>.service`，通过 `%i` 解析角色，日志走 `journalctl -u smart-scheduling@orchestrator`。

---

## 5. Nginx 反代（HTTPS 卸载）

- 将 `deploy/nginx/smart-scheduling.conf` 纳入站点配置（含 `server_name`、证书路径）。
- 特性：HTTPS 终止、HSTS/安全头、`/metrics` 仅限内网（`allow/deny`）、写接口（`/api/orders`、`/api/reschedule`、`/work_orders/replace_planned`）限速、CORS 由后端白名单控制。
- 反代后端指向编排器 `:5000`（看板与 API 统一入口）；三系统端口**不对外**。

---

## 6. CI（GitHub Actions）

`.github/workflows/ci.yml` 在每次 push/PR 执行：
1. 多 Python 版本（`3.10/3.11/3.12/3.13`）`compileall` 语法校验。
2. `python run.py --print-config` 配置校验（强校验路径）。
3. `pytest` 测试套件。
4. `docker build` 镜像构建校验。

> 镜像推送生产仓库（如 GHCR/ECR）通常需要在此步骤后追加登录与 `docker push`，按企业镜像仓库调整。

---

## 7. 生产配置基线（必做）

```bash
APP_ENV=production
AUTH_ENABLED=true
API_KEYS=<真实密钥，非空>
CORS_ORIGINS=https://dashboard.your-domain.com
SIM_ENABLED=false
DATA_SOURCE=rest
UPSTREAM_ERP_URL/WMS_URL/MES_URL=<真实系统地址>
METRICS_ENABLED=true        # 配合 Prometheus 抓取，限制 /metrics 访问网段
SQLITE_JOURNAL_MODE=DELETE  # 默认；如需更高并发可 WAL（需保证进程不被强杀留锁）
```

> 以上任一项不达标，启动强校验即失败（见 `SECURITY.md` 第 4 节）。这是"能跑起来的生产实例默认安全"的保证。
