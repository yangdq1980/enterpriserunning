"""
数据访问层。

相较原实现的三点关键改进：
1. **显式事务**：提供 `transaction()` 上下文管理器。原实现的「先取消旧工单再插入新工单」
   分散在多次 HTTP 调用中，中途失败会留下「订单待排但工单已取消」的脏数据；
   现在该操作收敛到 MES 单一端点内的单个事务完成。
2. **方言抽象**：默认 SQLite（单机、零依赖），可切换 PostgreSQL（集群、高可用）。
   SQL 统一使用 `?` 占位符，由驱动层翻译，业务代码无需感知后端差异。
3. **连接管理**：SQLite 采用线程本地连接复用，默认 `journal_mode=DELETE`
   （崩溃后由 SQLite 自动回滚恢复，不留持久 `-wal` 锁，避免「上一进程被强杀后
   新进程打开库即 readonly/locked」这一类 Windows 下的典型故障）；
   如需更高并发读可设 `SQLITE_JOURNAL_MODE=WAL`。busy_timeout 与写重试退避
   共同承担多线程/多进程并发写。
"""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from app.config import get_settings
from app.errors import AppError
from app.logging_setup import get_logger

log = get_logger("db")

# DDL 方言占位符：由各后端替换为自身语法
DIALECT_TOKENS = {
    "sqlite": {
        "{PK_AUTO}": "INTEGER PRIMARY KEY AUTOINCREMENT",
        "{PK}": "INTEGER PRIMARY KEY",
        "{TEXT}": "TEXT",
        "{REAL}": "REAL",
        "{INT}": "INTEGER",
        "{NOW}": "CURRENT_TIMESTAMP",
    },
    "postgres": {
        "{PK_AUTO}": "BIGSERIAL PRIMARY KEY",
        "{PK}": "BIGINT PRIMARY KEY",
        "{TEXT}": "TEXT",
        "{REAL}": "DOUBLE PRECISION",
        "{INT}": "BIGINT",
        "{NOW}": "CURRENT_TIMESTAMP",
    },
}


def render_ddl(sql: str, backend: str) -> str:
    for token, replacement in DIALECT_TOKENS[backend].items():
        sql = sql.replace(token, replacement)
    return sql


class DatabaseError(AppError):
    code = "database_error"


# ---------------------------------------------------------------- SQLite

class SqliteDatabase:
    """SQLite 后端：单机部署默认选择。

    适用规模：订单/工单量级在百万行以内、单节点写入。
    需要多副本写入或跨可用区高可用时，切换 PostgreSQL 后端。
    """

    backend = "sqlite"

    def __init__(self, path: str, busy_timeout_ms: int = 30000,
                 journal_mode: str = "DELETE"):
        self.path = path
        self.busy_timeout_ms = busy_timeout_ms
        self.journal_mode = journal_mode
        self._local = threading.local()
        # 必须为可重入锁：transaction() 持锁 yield 期间，块内的 execute/executemany
        # 会再次获取同一把锁；若用普通 Lock 将造成同线程重入死锁（写入全部卡死）。
        self._write_lock = threading.RLock()

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=self.busy_timeout_ms / 1000.0,
                                   check_same_thread=False, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")
            # 默认 DELETE：崩溃后自动回滚，不留持久 -wal 锁；WAL 模式可用于高并发读。
            conn.execute(f"PRAGMA journal_mode={self.journal_mode}")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return conn

    @staticmethod
    def _is_transient_lock(err: Exception) -> bool:
        msg = str(err).lower()
        return ("locked" in msg or "busy" in msg or "readonly" in msg
                or "database is locked" in msg)

    def _with_retry(self, op: Callable[[], Any], attempts: int = 5) -> Any:
        """对写操作做指数退避重试，吸收短暂的锁竞争（多进程并发迁移等场景）。"""
        delay = 0.1
        last = None
        for i in range(attempts):
            try:
                return op()
            except sqlite3.OperationalError as exc:
                last = exc
                if not self._is_transient_lock(exc) or i == attempts - 1:
                    raise
                time.sleep(delay)
                delay = min(delay * 2, 2.0)
        raise last  # type: ignore[return-value]

    def query(self, sql: str, params: Sequence = ()) -> List[Dict[str, Any]]:
        cur = self._conn().execute(sql, tuple(params))
        try:
            return [dict(row) for row in cur.fetchall()]
        finally:
            cur.close()

    def query_one(self, sql: str, params: Sequence = ()) -> Optional[Dict[str, Any]]:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def execute(self, sql: str, params: Sequence = ()) -> int:
        """执行写语句并自动提交；返回 lastrowid（无则返回受影响行数）。"""
        with self._write_lock:
            conn = self._conn()
            in_tx = getattr(self._local, "in_tx", False)
            if not in_tx:
                conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(sql, tuple(params))
            result = cur.lastrowid if cur.lastrowid else cur.rowcount
            cur.close()
            if not in_tx:
                conn.execute("COMMIT")
            return result

    def executemany(self, sql: str, seq_params: Iterable[Sequence]) -> None:
        with self._write_lock:
            conn = self._conn()
            in_tx = getattr(self._local, "in_tx", False)
            if not in_tx:
                conn.execute("BEGIN IMMEDIATE")
            conn.executemany(sql, [tuple(p) for p in seq_params])
            if not in_tx:
                conn.execute("COMMIT")

    def executescript(self, script: str) -> None:
        with self._write_lock:
            self._with_retry(lambda: self._conn().executescript(script))

    @contextmanager
    def transaction(self):
        """显式事务：块内所有写操作原子生效，异常自动回滚。"""
        with self._write_lock:
            conn = self._conn()
            if getattr(self._local, "in_tx", False):
                yield self          # 支持嵌套调用（复用外层事务）
                return
            conn.execute("BEGIN IMMEDIATE")
            self._local.in_tx = True
            try:
                yield self
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            finally:
                self._local.in_tx = False

    def ping(self) -> bool:
        self.query("SELECT 1")
        return True

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None


# ---------------------------------------------------------------- PostgreSQL

_QMARK = re.compile(r"\?")


class PostgresDatabase:
    """PostgreSQL 后端：集群 / 高可用部署选择。

    需要额外安装驱动：`pip install "psycopg[binary]>=3.1"`。
    业务 SQL 仍使用 `?` 占位符，此处翻译为 `%s`，保持业务层与后端解耦。

    注意：本后端为可选扩展，请在目标环境执行 `python -m app.cli check-db` 验证连通性
    与迁移结果后再投入生产（详见 docs/DEPLOYMENT.md「PostgreSQL 后端启用」章节）。
    """

    backend = "postgres"

    def __init__(self, dsn: str, schema: str, statement_timeout_ms: int = 15000):
        try:
            import psycopg  # type: ignore
            from psycopg.rows import dict_row  # type: ignore
        except ImportError as exc:  # pragma: no cover - 取决于目标环境
            raise DatabaseError(
                "DB_BACKEND=postgres 需要安装驱动：pip install \"psycopg[binary]>=3.1\""
            ) from exc
        self._psycopg = psycopg
        self._dict_row = dict_row
        self.dsn = dsn
        self.schema = schema
        self.statement_timeout_ms = statement_timeout_ms
        self._local = threading.local()

    def _conn(self):
        conn = getattr(self._local, "conn", None)
        if conn is None or conn.closed:
            conn = self._psycopg.connect(self.dsn, row_factory=self._dict_row,
                                         autocommit=True)
            with conn.cursor() as cur:
                cur.execute(f"CREATE SCHEMA IF NOT EXISTS {self.schema}")
                cur.execute(f"SET search_path TO {self.schema}")
                cur.execute(f"SET statement_timeout = {self.statement_timeout_ms}")
            self._local.conn = conn
        return conn

    @staticmethod
    def _translate(sql: str) -> str:
        return _QMARK.sub("%s", sql)

    def query(self, sql: str, params: Sequence = ()) -> List[Dict[str, Any]]:
        with self._conn().cursor() as cur:
            cur.execute(self._translate(sql), tuple(params))
            return [dict(r) for r in cur.fetchall()]

    def query_one(self, sql: str, params: Sequence = ()) -> Optional[Dict[str, Any]]:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def execute(self, sql: str, params: Sequence = ()) -> int:
        translated = self._translate(sql)
        returning = translated.rstrip().rstrip(";")
        with self._conn().cursor() as cur:
            if translated.lstrip().upper().startswith("INSERT") \
                    and "RETURNING" not in translated.upper():
                cur.execute(returning + " RETURNING id", tuple(params))
                row = cur.fetchone()
                return int(row["id"]) if row else 0
            cur.execute(translated, tuple(params))
            return cur.rowcount

    def executemany(self, sql: str, seq_params: Iterable[Sequence]) -> None:
        with self._conn().cursor() as cur:
            cur.executemany(self._translate(sql), [tuple(p) for p in seq_params])

    def executescript(self, script: str) -> None:
        with self._conn().cursor() as cur:
            cur.execute(script)

    @contextmanager
    def transaction(self):
        conn = self._conn()
        if getattr(self._local, "in_tx", False):
            yield self
            return
        conn.autocommit = False
        self._local.in_tx = True
        try:
            yield self
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            self._local.in_tx = False
            conn.autocommit = True

    def ping(self) -> bool:
        self.query("SELECT 1")
        return True

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None and not conn.closed:
            conn.close()
            self._local.conn = None


# ---------------------------------------------------------------- 工厂

_databases: Dict[str, Any] = {}
_factory_lock = threading.Lock()


def get_database(name: str):
    """按逻辑库名获取数据库句柄（erp / wms / mes / platform）。

    SQLite 下对应独立的 .db 文件；PostgreSQL 下对应同一实例中的独立 schema。
    这样「三套系统各自独立存储」的边界在两种后端下都成立。
    """
    with _factory_lock:
        if name in _databases:
            return _databases[name]
        cfg = get_settings().database
        if cfg.backend == "sqlite":
            db = SqliteDatabase(cfg.sqlite_path(name), cfg.busy_timeout_ms,
                                 cfg.sqlite_journal_mode)
        else:
            db = PostgresDatabase(cfg.pg_dsn, schema=name,
                                  statement_timeout_ms=cfg.statement_timeout_ms)
        _databases[name] = db
        log.info("数据库句柄已创建", fields={"name": name, "backend": cfg.backend})
        return db


def reset_registry() -> None:
    """仅供测试使用：关闭并清空所有句柄。"""
    with _factory_lock:
        for db in _databases.values():
            try:
                db.close()
            except Exception:
                pass
        _databases.clear()
