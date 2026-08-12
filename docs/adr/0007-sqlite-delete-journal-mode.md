# ADR-0007 SQLite 默认 DELETE 日志模式

- 状态：已采纳（Accepted）
- 日期：2026-08-12

## 背景
初版使用 WAL 日志模式。当进程被强杀（如 `Ctrl+C` 未优雅退出、容器 OOMKill、IDE 中断）时，会遗留 `-wal/-shm` 文件；后续进程打开同一库需写锁恢复，若原句柄未释放则报 `database is locked` / `readonly database`，且 `-wal/-shm` 被活进程占用无法删除，难以自愈。

## 决策
默认 `PRAGMA journal_mode=DELETE`（`SQLITE_JOURNAL_MODE` 可切回 `WAL`）。DELETE 模式下崩溃不产生持久 WAL 锁，下次启动自动回滚恢复。同时：写操作加重试退避吸收短暂锁竞争；`run.py` 按角色仅迁移自身库，消除多容器争抢同一 SQLite 文件；锁错误给出友好提示（退出码 3 + 解决建议）。

## 结果
- 正向：进程异常退出不再留下持久锁，部署自愈能力显著增强；复现问题可经 `SQLITE_DIR` 换目录绕过。
- 负向：DELETE 模式并发写吞吐低于 WAL；高并发场景建议切 `WAL` 或 `DB_BACKEND=postgres`。

## 备选
- 坚持 WAL：并发更优但遗留锁问题突出——仅在可控优雅停机环境采用。
