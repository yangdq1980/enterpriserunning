"""
数据源适配层。

采集 Agent 不再直接绑定「内置模拟系统」，而是面向 `SourceAdapter` 抽象编程。
通过 `DATA_SOURCE` 环境变量在两种实现间切换：
- `simulator`：读取内置 ERP/WMS/MES 参考实现（演示 / 影子验证）；
- `rest`：读取企业真实 ERP/WMS/MES 的 REST 接口（生产）。

对接真实系统时，通常只需实现/配置一个字段映射，无需改动任何排产逻辑，
这正是「采集与决策解耦」带来的可移植性。
"""
from __future__ import annotations

from app.adapters.base import (AggregatedContext, MesAdapter, SourceAdapter,
                               WmsAdapter, ErpAdapter)
from app.adapters.factory import get_adapters

__all__ = ["SourceAdapter", "ErpAdapter", "WmsAdapter", "MesAdapter",
           "AggregatedContext", "get_adapters"]
