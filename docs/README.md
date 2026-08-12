# 文档中心（Documentation Index）

企业级工业智能排产多 Agent 协作系统——同步文档体系。

## 上手与部署
| 文档 | 内容 |
|---|---|
| [QUICKSTART.md](QUICKSTART.md) | 从零到可运行的初始化与运行步骤、一键验证、排错 |
| [DEPLOY.md](DEPLOY.md) | Docker / Compose / Kubernetes / systemd / Nginx / CI 部署操作 |
| [OPERATIONS.md](OPERATIONS.md) | 运维：探针、日志、迁移、故障处置、备份恢复、升级、调优 |

## 设计与集成
| 文档 | 内容 |
|---|---|
| [DESIGN.md](DESIGN.md) | 架构、角色划分、数据流、关键设计决策、扩展点 |
| [INTEGRATION.md](INTEGRATION.md) | 真实系统对接：适配器契约、rest 切换、字段一致性、降级 |

## 接口与安全
| 文档 | 内容 |
|---|---|
| [API.md](API.md) | 全部 HTTP 路由、鉴权速览、核心写接口字段、错误码 |
| [SECURITY.md](SECURITY.md) | 鉴权模型、TLS、CORS、配置强校验、密钥管理、审计 |

## 协作与决策
| 文档 | 内容 |
|---|---|
| [GITHUB.md](GITHUB.md) | 仓库地址、推送步骤、提交规范、分支/发布流程 |
| [adr/](adr/) | 架构决策记录（零依赖、角色拆分、适配器、原子提交、迁移、强校验、日志模式） |

## 阅读顺序建议
1. 想立刻跑起来 → `QUICKSTART.md`
2. 理解系统 → `DESIGN.md` → `API.md`
3. 接真实系统 → `INTEGRATION.md`
4. 上生产 → `DEPLOY.md` → `SECURITY.md` → `OPERATIONS.md`
5. 参与共建 → `GITHUB.md` + `adr/`
