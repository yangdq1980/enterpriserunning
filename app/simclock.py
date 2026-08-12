"""
时间基准。

同一套排产逻辑需要在两种时间语义下工作：
- **仿真模式**（SIM_ENABLED=true）：真实 1 秒放大为 N 个仿真分钟，便于演示与压测，
  几分钟内即可观察到跨班次的排产动态；
- **真实模式**（SIM_ENABLED=false，即生产环境）：时间轴就是真实时钟，
  单位统一为「分钟」，起点为 Unix 纪元，与企业系统的时间戳可直接互转。

所有对外暴露的时间字段统一为「绝对分钟」浮点数，避免时区与格式在模块间反复转换。
"""
from __future__ import annotations

import time

from app.config import get_settings


class Clock:
    def __init__(self):
        s = get_settings()
        self.mode = "sim" if s.simulation.enabled else "real"
        self.min_per_sec = s.simulation.min_per_sec
        self.start_hour = s.simulation.start_hour
        self._wall_start = time.time()
        self._base_min = self.start_hour * 60.0

    # ------------------------------------------------------------ 查询
    def now_abs(self) -> float:
        """当前绝对分钟。"""
        if self.mode == "real":
            return time.time() / 60.0
        return self._base_min + (time.time() - self._wall_start) * self.min_per_sec

    def now_min(self) -> float:
        """自时间轴起点经过的分钟数（仿真模式下从 0 增长）。"""
        if self.mode == "real":
            return self.now_abs()
        return (time.time() - self._wall_start) * self.min_per_sec

    def from_now(self, delta_min: float) -> float:
        return self.now_abs() + delta_min

    def to_epoch(self, abs_min: float) -> float:
        """绝对分钟 → Unix 时间戳（仅真实模式有严格意义）。"""
        if self.mode == "real":
            return abs_min * 60.0
        return self._wall_start + (abs_min - self._base_min) / self.min_per_sec

    def fmt(self, abs_min: float | None) -> str:
        if abs_min is None:
            return "-"
        if self.mode == "real":
            return time.strftime("%m-%d %H:%M", time.localtime(abs_min * 60.0))
        total = int(round(abs_min))
        days, rem = divmod(total, 1440)
        hours, minutes = divmod(rem, 60)
        return f"D{days + 1} {hours:02d}:{minutes:02d}" if days > 0 \
            else f"{hours:02d}:{minutes:02d}"

    def describe(self) -> dict:
        return {"mode": self.mode, "min_per_sec": self.min_per_sec,
                "now_abs": round(self.now_abs(), 2), "now_str": self.fmt(self.now_abs())}


_clock: Clock | None = None


def get_clock() -> Clock:
    global _clock
    if _clock is None:
        _clock = Clock()
    return _clock


def reset_clock() -> None:
    global _clock
    _clock = None


# ---- 模块级便捷函数 ----
def now_abs() -> float:
    return get_clock().now_abs()


def now_min() -> float:
    return get_clock().now_min()


def from_now(delta_min: float) -> float:
    return get_clock().from_now(delta_min)


def fmt(abs_min: float | None) -> str:
    return get_clock().fmt(abs_min)
