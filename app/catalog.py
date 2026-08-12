"""
主数据目录（演示种子数据）。

生产环境下主数据来自企业 ERP/PLM，本文件仅在 `DB_SEED_ON_EMPTY=true`
且目标表为空时用于快速拉起可演示环境。所有 id 显式固定，保证跨库关联稳定。

对接真实主数据的方式见 docs/INTEGRATION.md：
既可以走 REST 适配器实时拉取，也可以用 `scripts/import_master_data.py` 批量导入。
"""
from __future__ import annotations

MACHINE_TYPES = ("CNC", "ASSY", "PACK")  # 加工 / 装配 / 包装

# 设备：(id, 名称, 类型, 理论产能_件每小时)
MACHINES = [
    (1, "CNC-01", "CNC", 60),
    (2, "CNC-02", "CNC", 60),
    (3, "CNC-03", "CNC", 60),
    (4, "ASSY-01", "ASSY", 50),
    (5, "ASSY-02", "ASSY", 50),
    (6, "ASSY-03", "ASSY", 50),
    (7, "PACK-01", "PACK", 120),
    (8, "PACK-02", "PACK", 120),
]

# 物料：(id, 名称, 单位, 初始库存, 安全库存)
MATERIALS = [
    (1, "钢材", "kg", 5000, 800),
    (2, "润滑油", "L", 800, 150),
    (3, "PCB板", "pcs", 3000, 500),
    (4, "芯片", "pcs", 12000, 2000),
    (5, "连接器", "pcs", 9000, 1500),
    (6, "铝材", "kg", 4000, 600),
    (7, "纸箱", "pcs", 6000, 1000),
    (8, "胶带", "roll", 1500, 200),
]

# 产品：(id, SKU, 名称, 单件标准工时_分钟, 所需设备类型, BOM[(物料id, 单件耗用)])
PRODUCTS = [
    (1, "SKU-A100", "精密齿轮", 1.2, "CNC", [(1, 2.0), (2, 0.1)]),
    (2, "SKU-B200", "控制板", 0.8, "ASSY", [(3, 1.0), (4, 4.0), (5, 6.0)]),
    (3, "SKU-C300", "金属外壳", 0.9, "CNC", [(6, 3.0)]),
    (4, "SKU-D400", "半成品装配", 1.5, "ASSY", [(1, 1.0), (3, 1.0), (6, 1.0)]),
    (5, "SKU-E500", "包装箱", 0.3, "PACK", [(7, 1.0), (8, 0.2)]),
    (6, "SKU-F600", "整机成品", 0.6, "PACK", [(7, 1.0), (4, 2.0)]),
]

# 客户：(id, 名称, 编码)
CUSTOMERS = [
    (1, "华东机械", "CU-EAST-01"),
    (2, "南方电子", "CU-SOUTH-02"),
    (3, "北方重工", "CU-NORTH-03"),
    (4, "长三角配套", "CU-YRD-04"),
    (5, "海外贸易A", "CU-OVS-05"),
]

PRIORITY_NAMES = {1: "低", 2: "中低", 3: "中", 4: "高", 5: "特急"}

ORDER_STATUSES = ("pending", "scheduled", "in_production", "done", "cancelled")
WORK_ORDER_STATUSES = ("planned", "running", "done", "cancelled")
MACHINE_STATUSES = ("idle", "busy", "maintenance", "breakdown")

PRODUCT_BY_ID = {p[0]: p for p in PRODUCTS}
MATERIAL_BY_ID = {m[0]: m for m in MATERIALS}
MACHINE_BY_ID = {m[0]: m for m in MACHINES}
BOM_BY_PRODUCT = {p[0]: p[5] for p in PRODUCTS}
PRODUCT_NAME = {p[0]: p[2] for p in PRODUCTS}


def product_by_id(pid: int):
    return PRODUCT_BY_ID.get(pid)
