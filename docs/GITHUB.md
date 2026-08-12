# GitHub 共享手册（Repository & Collaboration）

> 本仓库地址：`https://github.com/yangdq1980/enterpriserunning.git`
> 本地已 `git init` 并完成初始提交；推送需在本机（具互联网）执行（受限环境无法直连 GitHub）。

---

## 1. 本地已就绪状态

- 分支：`main`
- 初始提交：`5b20e1e`（工业智能排产多 Agent 协作系统，生产级）
- 远程：`origin` → `https://github.com/yangdq1980/enterpriserunning.git`
- 已纳入 81 个文件；`.gitignore` 已排除 `data/`、`.workbuddy/`、`.env`、`*.db*`、`__pycache__` 等

---

## 2. 推送（在本机执行）

```bash
cd G:/workbuddy/workspace/multiagent
git remote -v                # 确认 origin 指向 enterpriserunning
git push -u origin main
```

若远端仓库非空（已有 README/初始提交）导致非快进，先拉取再合：
```bash
git pull origin main --rebase   # 或 --allow-unrelated-histories 首次
git push -u origin main
```
> 建议在 GitHub 网页端新建**空仓库**（不要勾选初始化 README/LICENSE），首次推送最顺畅。

---

## 3. 提交规范

- 提交信息采用「中文主题 + 要点」风格，首行概括、空行后列要点（见初始提交）。
- 原子提交：一个逻辑改动一个提交，避免巨型混合提交。
- 敏感信息**绝不提交**：密钥走环境变量/Secret；`.gitignore` 已兜底。

---

## 4. 分支与协作

推荐流程：
1. `main` 为保护分支，仅经 PR 合入。
2. 功能分支 `feat/xxx`、修复 `fix/xxx`、文档 `docs/xxx`。
3. PR 触发 `.github/workflows/ci.yml`：多 Python 版本 `compileall` + 配置校验 + `pytest` + `docker build`。
4. 评审通过、CI 绿，再合入 `main`。

---

## 5. 版本与发布

- `CHANGELOG.md` 记录每个版本变更（初始版已写入）。
- 发布打 tag：`git tag -a v1.0.0 -m "v1.0.0 生产可用" && git push origin v1.0.0`。
- 镜像发布：在 CI 中登录企业镜像仓库后 `docker build` + `docker push`（按 `DEPLOY.md` 第 6 节扩展）。

---

## 6. 仓库内容速览

```
app/                  # 标准库内核（http/db/systems/orchestrator/solver/decide/adapters/migrations）
  systems/            # erp/wms/mes 业务服务
  adapters/           # simulator / rest 数据源适配器
deploy/               # k8s / systemd / nginx 部署产物
docker-compose.yml    # 单机四服务
Dockerfile            # python:3.13-slim 非 root
.github/workflows/ci.yml
docs/                 # DESIGN/API/SECURITY/INTEGRATION/DEPLOY/OPERATIONS/QUICKSTART/GITHUB + adr/
tests/                # pytest 套件（22 例）
run.py                # 角色化启动入口
pyproject.toml / Makefile / LICENSE / CONTRIBUTING.md / CHANGELOG.md
```

---

## 7. 本地常用命令

```bash
make test           # 跑测试
make lint           # compileall 语法校验
make migrate        # 幂等迁移
make run            # 单进程启动
python run.py --print-config   # 打印生效配置
```
