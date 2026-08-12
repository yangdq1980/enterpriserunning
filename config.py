"""
OpenClaw 本地环境 - 工业制造业智能排产多Agent协作系统
全局配置：端口、路径、仿真时钟比例、可选云 LLM 环境变量。
"""
import os

# ---- 路径 ----
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
os.makedirs(DATA_DIR, exist_ok=True)

ERP_DB = os.path.join(DATA_DIR, "erp.db")
WMS_DB = os.path.join(DATA_DIR, "wms.db")
MES_DB = os.path.join(DATA_DIR, "mes.db")

# ---- 服务端口（各自独立 API）----
ERP_PORT = 5101
WMS_PORT = 5102
MES_PORT = 5103
ORCH_PORT = 5000  # 编排服务 + 看板

# 系统基础地址（agent 通过 HTTP 调用）
ERP_URL = f"http://127.0.0.1:{ERP_PORT}"
WMS_URL = f"http://127.0.0.1:{WMS_PORT}"
MES_URL = f"http://127.0.0.1:{MES_PORT}"

# ---- 仿真时钟比例 ----
# 1 个真实秒 = SIM_MIN_PER_SEC 个仿真分钟。放大时间便于演示“实时动态”。
SIM_MIN_PER_SEC = 2.0
# 仿真时钟起点：08:00（绝对分钟）
SIM_START_HOUR = 8

# ---- 可选：云 LLM（仅用于审核 Agent 的自然语言决策理由）----
# 留空则使用内置规则式审核，系统完全离线可运行。
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")
LLM_MODEL = os.environ.get("LLM_MODEL", "gpt-4o-mini")
