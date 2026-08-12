"""
指标采集与 Prometheus 文本暴露（标准库实现，零依赖）。

生产落地必须可监控。这里提供最小可用的 Counter / Gauge / Histogram，
通过 `/metrics` 以 Prometheus exposition format 暴露，可直接被 Prometheus 抓取，
无需引入 prometheus_client。
"""
from __future__ import annotations

import threading
import time
from typing import Dict, Iterable, Tuple

_LabelKey = Tuple[Tuple[str, str], ...]

DEFAULT_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)


def _labels_key(labels: dict | None) -> _LabelKey:
    if not labels:
        return ()
    return tuple(sorted((str(k), str(v)) for k, v in labels.items()))


def _render_labels(key: _LabelKey) -> str:
    if not key:
        return ""
    inner = ",".join(f'{k}="{_escape(v)}"' for k, v in key)
    return "{" + inner + "}"


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class _Metric:
    def __init__(self, name: str, help_text: str, mtype: str):
        self.name = name
        self.help = help_text
        self.type = mtype
        self._lock = threading.Lock()


class Counter(_Metric):
    def __init__(self, name, help_text):
        super().__init__(name, help_text, "counter")
        self._values: Dict[_LabelKey, float] = {}

    def inc(self, amount: float = 1.0, **labels) -> None:
        key = _labels_key(labels)
        with self._lock:
            self._values[key] = self._values.get(key, 0.0) + amount

    def render(self) -> Iterable[str]:
        yield f"# HELP {self.name} {self.help}"
        yield f"# TYPE {self.name} counter"
        with self._lock:
            items = list(self._values.items())
        if not items:
            yield f"{self.name} 0"
        for key, value in items:
            yield f"{self.name}{_render_labels(key)} {value:g}"


class Gauge(_Metric):
    def __init__(self, name, help_text):
        super().__init__(name, help_text, "gauge")
        self._values: Dict[_LabelKey, float] = {}

    def set(self, value: float, **labels) -> None:
        with self._lock:
            self._values[_labels_key(labels)] = float(value)

    def render(self) -> Iterable[str]:
        yield f"# HELP {self.name} {self.help}"
        yield f"# TYPE {self.name} gauge"
        with self._lock:
            items = list(self._values.items())
        if not items:
            yield f"{self.name} 0"
        for key, value in items:
            yield f"{self.name}{_render_labels(key)} {value:g}"


class Histogram(_Metric):
    def __init__(self, name, help_text, buckets=DEFAULT_BUCKETS):
        super().__init__(name, help_text, "histogram")
        self.buckets = tuple(sorted(buckets))
        self._counts: Dict[_LabelKey, list] = {}
        self._sums: Dict[_LabelKey, float] = {}
        self._totals: Dict[_LabelKey, int] = {}

    def observe(self, value: float, **labels) -> None:
        key = _labels_key(labels)
        with self._lock:
            counts = self._counts.setdefault(key, [0] * len(self.buckets))
            for i, upper in enumerate(self.buckets):
                if value <= upper:
                    counts[i] += 1
            self._sums[key] = self._sums.get(key, 0.0) + value
            self._totals[key] = self._totals.get(key, 0) + 1

    def time(self, **labels):
        return _Timer(self, labels)

    def render(self) -> Iterable[str]:
        yield f"# HELP {self.name} {self.help}"
        yield f"# TYPE {self.name} histogram"
        with self._lock:
            keys = list(self._counts.keys())
            counts = {k: list(v) for k, v in self._counts.items()}
            sums = dict(self._sums)
            totals = dict(self._totals)
        for key in keys:
            cumulative = 0
            for i, upper in enumerate(self.buckets):
                cumulative = counts[key][i]
                label = _render_labels(key + (("le", f"{upper:g}"),))
                yield f"{self.name}_bucket{label} {cumulative}"
            inf_label = _render_labels(key + (("le", "+Inf"),))
            yield f"{self.name}_bucket{inf_label} {totals[key]}"
            yield f"{self.name}_sum{_render_labels(key)} {sums[key]:g}"
            yield f"{self.name}_count{_render_labels(key)} {totals[key]}"


class _Timer:
    def __init__(self, hist: Histogram, labels: dict):
        self.hist = hist
        self.labels = labels

    def __enter__(self):
        self.start = time.perf_counter()
        return self

    def __exit__(self, *exc):
        self.hist.observe(time.perf_counter() - self.start, **self.labels)
        return False


class Registry:
    def __init__(self):
        self._metrics: list = []
        self._lock = threading.Lock()

    def register(self, metric):
        with self._lock:
            self._metrics.append(metric)
        return metric

    def render(self) -> str:
        chunks = []
        with self._lock:
            metrics = list(self._metrics)
        for metric in metrics:
            chunks.extend(metric.render())
        return "\n".join(chunks) + "\n"


REGISTRY = Registry()

# ---- 业务与技术指标定义 ----
http_requests_total = REGISTRY.register(
    Counter("scheduling_http_requests_total", "HTTP 请求总数"))
http_request_duration_seconds = REGISTRY.register(
    Histogram("scheduling_http_request_duration_seconds", "HTTP 请求耗时（秒）"))
upstream_calls_total = REGISTRY.register(
    Counter("scheduling_upstream_calls_total", "上游系统调用总数"))
upstream_failures_total = REGISTRY.register(
    Counter("scheduling_upstream_failures_total", "上游系统调用失败总数"))
schedule_runs_total = REGISTRY.register(
    Counter("scheduling_runs_total", "排产求解执行总数"))
schedule_commits_total = REGISTRY.register(
    Counter("scheduling_commits_total", "排产方案落地总数"))
schedule_skipped_total = REGISTRY.register(
    Counter("scheduling_skipped_total", "因数据质量或上游故障跳过落地的次数"))
schedule_duration_seconds = REGISTRY.register(
    Histogram("scheduling_solve_duration_seconds", "排产求解耗时（秒）"))
pending_orders = REGISTRY.register(
    Gauge("scheduling_pending_orders", "当前待排产订单数"))
plan_on_time_rate = REGISTRY.register(
    Gauge("scheduling_plan_on_time_rate", "当前生效计划准时交付率"))
plan_utilization = REGISTRY.register(
    Gauge("scheduling_plan_utilization", "当前生效计划设备利用率"))
plan_shortages = REGISTRY.register(
    Gauge("scheduling_plan_shortages", "当前生效计划缺料次数"))
machines_by_status = REGISTRY.register(
    Gauge("scheduling_machines", "各状态设备数量"))
build_info = REGISTRY.register(
    Gauge("scheduling_build_info", "构建信息（值恒为 1，标签携带版本）"))
orchestrator_up = REGISTRY.register(
    Gauge("scheduling_orchestrator_up", "编排器循环是否健康（1/0）"))
last_success_timestamp = REGISTRY.register(
    Gauge("scheduling_last_success_timestamp_seconds", "最近一次成功排产的 Unix 时间戳"))


def render() -> str:
    return REGISTRY.render()
