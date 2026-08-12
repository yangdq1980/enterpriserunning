"""
事件流。

原实现只有一个进程内内存列表：进程重启即全部丢失，角色化/多副本部署时
看板也读不到其他进程产生的事件。现在改为「内存环形缓冲 + 持久化到 platform 库」双写：
- 内存缓冲保证看板轮询的低延迟；
- 持久化保证重启不丢、多进程可共享、支持按时间range 追溯。

持久化失败不影响主流程（事件流是可观测性设施，不能反过来拖垮业务）。
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from typing import Deque, Dict, List, Optional

from app.logging_setup import get_logger

log = get_logger("eventlog")

MAX_MEMORY_EVENTS = 500

_events: Deque[Dict] = deque(maxlen=MAX_MEMORY_EVENTS)
_lock = threading.Lock()
_persist_enabled = False


def enable_persistence(enabled: bool = True) -> None:
    """由启动流程在迁移完成后开启，避免建表前写入。"""
    global _persist_enabled
    _persist_enabled = enabled


def push(kind: str, message: str, extra: Optional[dict] = None) -> None:
    event = {"ts": time.time(), "kind": kind, "msg": message, "extra": extra or {}}
    with _lock:
        _events.append(event)
    if _persist_enabled:
        _persist(event)


def _persist(event: Dict) -> None:
    try:
        from app.db import get_database
        db = get_database("platform")
        db.execute(
            "INSERT INTO event_log(kind, message, extra_json, created_at) VALUES(?,?,?,?)",
            (event["kind"], event["msg"],
             json.dumps(event["extra"], ensure_ascii=False), event["ts"]))
    except Exception as exc:
        log.debug("事件持久化失败（已忽略）", fields={"error": str(exc)})


def recent(limit: int = 50) -> List[Dict]:
    with _lock:
        items = list(_events)[-limit:]
    return list(reversed(items))


def recent_persisted(limit: int = 200, kind: str | None = None) -> List[Dict]:
    """从持久化存储读取历史事件（跨进程、跨重启）。"""
    from app.db import get_database
    db = get_database("platform")
    if kind:
        rows = db.query(
            "SELECT kind, message, extra_json, created_at FROM event_log "
            "WHERE kind=? ORDER BY id DESC LIMIT ?", (kind, limit))
    else:
        rows = db.query(
            "SELECT kind, message, extra_json, created_at FROM event_log "
            "ORDER BY id DESC LIMIT ?", (limit,))
    out = []
    for row in rows:
        try:
            extra = json.loads(row.get("extra_json") or "{}")
        except json.JSONDecodeError:
            extra = {}
        out.append({"ts": row["created_at"], "kind": row["kind"],
                    "msg": row["message"], "extra": extra})
    return out


def clear() -> None:
    with _lock:
        _events.clear()
