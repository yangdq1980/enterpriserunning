# 安全说明（Security）

> 本系统面向企业内部部署，安全边界以「网络隔离 + API Key 鉴权 + 配置强校验」为主，不内置账号体系。

## 1. 鉴权模型

- **开关**：`AUTH_ENABLED`，默认 dev=`false`、其他环境=`true`。生产**强制**开启。
- **密钥格式**：`API_KEYS=key1:role1,key2:role2`，`role ∈ reader | writer | admin`。
  - `reader`：只读（GET 类接口）。
  - `writer`：可读写（POST/PUT/PATCH 类接口）。
  - `admin`：全部权限。
- **传递**：请求头 `Authorization: Bearer <API_KEY>`。缺失/非法 → `401`；越权 → `403`。
- **公开接口**：`/health`、`/readyz` 免鉴权（供探针使用）；`/metrics` 受 `METRICS_ENABLED` 与网络策略约束。

### 1.1 密钥轮换
- 修改 `API_KEYS` 环境变量后重启进程即生效；旧 key 立即失效。
- K8s 场景将 `API_KEYS` 放入 `Secret`，通过 `kubectl rollout restart` 滚动生效。
- systemd 场景修改 `*.env` 后 `systemctl restart`。

---

## 2. 传输安全（TLS）

- 内核不终止 TLS。对外暴露一律经 **Nginx 反向代理**做 HTTPS 卸载（见 `deploy/nginx/`）。
- 内部服务间（编排器↔三系统、编排器↔上游真实系统）建议在同一可信网络内，或启用 `UPSTREAM_VERIFY_TLS=true`（默认）并配置可信 CA。
- 禁止将 `:5000/:5101/:5102/:5103` 直接暴露于公网。

---

## 3. CORS

- `CORS_ORIGINS`：逗号分隔的白名单域名（如 `https://dashboard.example.com`）。
- **生产禁止 `*`**。配置校验会在 `APP_ENV != dev` 且 `CORS_ORIGINS=*` 时直接启动失败。
- 仅当看板与 API 同源时可省略（由 Nginx 统一入口）。

---

## 4. 配置强校验（防误配置）

启动前 `Settings._validate()` 会拦截以下危险组合（生产必失败）：

| 拦截项 | 条件 | 报错 |
|---|---|---|
| 关鉴权 | `APP_ENV != dev` 且 `AUTH_ENABLED=false` | 生产环境禁止关闭鉴权 |
| CORS 通配 | `APP_ENV != dev` 且 `CORS_ORIGINS=*` | 生产环境禁止 CORS_ORIGINS=* |
| 启用模拟器 | `APP_ENV != dev` 且 `SIM_ENABLED=true` | 生产环境禁止使用模拟器 |
| 鉴权开但无密钥 | `AUTH_ENABLED=true` 且 `API_KEYS` 为空 | 无人可访问，请配置密钥 |

> 该机制确保"能跑起来的生产实例"默认处于安全基线之上。

---

## 5. 密钥与凭据管理

- **绝不提交真实密钥**：`deploy/k8s/02-secret.yaml` 仅为占位示例；真实值通过 `kubectl create secret` / Sealed Secrets / External Secrets / Vault Injector 注入。
- **上游系统令牌**：`UPSTREAM_AUTH_VALUE`（如 `Bearer xxx`）经环境变量注入，不落库、不进镜像。
- **LLM 密钥**：`LLM_API_KEY` 同样仅经环境变量。
- `.gitignore` 已排除 `.env`、`*.pem`、`id_rsa`、`data/`、`*.db*` 等。

---

## 6. 注入与输入安全

- 所有 SQL 走参数化（`?` 占位），无字符串拼接，规避 SQL 注入。
- 上游 REST 响应经 `httpclient` 统一解析，失败抛 `UpstreamError`，编排器捕获跳过本轮，避免脏数据进入排产。
- 路由为正则精确匹配，未知路径返回 `404`，不暴露内部路径结构。

---

## 7. 审计

- `AUDIT_ENABLED=true` 时决策与提交动作写入审计记录（含 `rationale`、`chosen_strategy`、`plan_version`）。
- MES `commit_log` 记录每次 `replace_planned` 的 `idempotency_key`、是否命中幂等、创建工单数，供事后追溯。

---

## 8. 最小暴露清单（运维检查项）

- [ ] 仅 `:5000`（看板/API）经 Nginx HTTPS 对外，三系统端口仅内网可达。
- [ ] `AUTH_ENABLED=true` 且 `API_KEYS` 已配置（非空）。
- [ ] `CORS_ORIGINS` 为具体域名，非 `*`。
- [ ] `SIM_ENABLED=false`、`DATA_SOURCE=rest`（真实环境）。
- [ ] 密钥来自 Secret/环境变量，仓库内无明文。
- [ ] `METRICS_ENABLED` 按需开启，且 `/metrics` 仅限监控网段访问（Nginx `allow/deny`）。
