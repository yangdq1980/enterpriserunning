"""全局事件日志：生成器 / 编排器 / Agent 共享，供看板实时展示动态。线程安全。"""
import threading
import time

_events = []
_lock = threading.Lock()
MAX = 200


def push(kind, msg, extra=None):
    with _lock:
        _events.append({"ts": time.time(), "kind": kind, "msg": msg, "extra": extra or {}})
        if len(_events) > MAX:
            del _events[: len(_events) - MAX]


def recent(n=50):
    with _lock:
        return list(reversed(_events[-n:]))
