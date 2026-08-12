"""SQLite 连接辅助：每请求独立连接，设置 busy_timeout 以支持多线程并发。"""
import sqlite3


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def rows_as_dicts(cur) -> list:
    return [dict(r) for r in cur.fetchall()]


def exec_sql(conn, sql: str, params=()):
    cur = conn.execute(sql, params)
    conn.commit()
    return cur
