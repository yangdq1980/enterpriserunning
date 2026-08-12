# ADR-0006 配置强校验

- 状态：已采纳（Accepted）
- 日期：2026-08-12

## 背景
误配置（关鉴权、CORS 通配、生产开模拟器）是常见安全事故与数据污染来源。

## 决策
`app/config.py` 的 `Settings._validate()` 在启动前拦截危险组合：生产环境禁止 `AUTH_ENABLED=false`、`CORS_ORIGINS=*`、`SIM_ENABLED=true`；鉴权开启但 `API_KEYS` 为空亦报错。所有配置来自环境变量（无隐式默认值绕过校验）。

## 结果
- 正向：「能启动的生产实例」默认处于安全基线之上；错误尽早失败（fail-fast）。
- 负向：需显式提供全部必填项，首次部署配置项较多（已用 `docs/QUICKSTART.md` 与 `DEPLOY.md` 收敛）。

## 备选
- 宽松默认值：上手快但易留安全隐患——否决。
