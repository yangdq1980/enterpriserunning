"""
仿真时钟：把真实时间映射为“仿真生产时间”，便于在测试环境中观察排产动态变化。
"""
import time
from config import SIM_MIN_PER_SEC, SIM_START_HOUR

SIM_START = time.time()
BASE_MIN = SIM_START_HOUR * 60  # 08:00 起的绝对分钟


def now_min() -> float:
    """当前仿真分钟（相对起点，从 0 增长）。"""
    return (time.time() - SIM_START) * SIM_MIN_PER_SEC


def now_abs() -> float:
    """当前仿真绝对分钟（含 08:00 起点）。"""
    return BASE_MIN + now_min()


def fmt(minutes) -> str:
    """把绝对分钟格式化为 Dx HH:MM（超过一天显示天数）。"""
    m = int(round(minutes))
    days = m // 1440
    rem = m % 1440
    h = rem // 60
    mm = rem % 60
    if days > 0:
        return f"D{days+1} {h:02d}:{mm:02d}"
    return f"{h:02d}:{mm:02d}"


def from_now(delta_min: float) -> float:
    """返回相对当前仿真时间 delta_min 分钟后的绝对分钟。"""
    return now_abs() + delta_min
