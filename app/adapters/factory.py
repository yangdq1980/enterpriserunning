"""适配器工厂：按 DATA_SOURCE 返回对应实现（单例）。"""
from __future__ import annotations

from app.config import get_settings

_adapters = None


def get_adapters():
    global _adapters
    if _adapters is None:
        source = get_settings().data_source
        if source == "rest":
            from app.adapters import rest
            _adapters = rest.build()
        else:
            from app.adapters import simulator
            _adapters = simulator.build()
    return _adapters


def reset_adapters() -> None:
    global _adapters
    _adapters = None
