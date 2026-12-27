"""Thread-safe operational metrics collector exported in Prometheus text format."""

from __future__ import annotations

import threading
from collections import defaultdict
from typing import Any


class MetricsRegistry:
    """Minimal dependency-free Prometheus text-format metrics registry."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self._hist_sum: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self._hist_count: dict[tuple[str, tuple[tuple[str, str], ...]], int] = defaultdict(int)
        self._gauges: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}

    @staticmethod
    def _key(name: str, labels: dict[str, str] | None) -> tuple[str, tuple[tuple[str, str], ...]]:
        return (name, tuple(sorted((labels or {}).items())))

    def inc(self, name: str, value: float = 1.0, labels: dict[str, str] | None = None) -> None:
        key = self._key(name, labels)
        with self._lock:
            self._counters[key] += float(value)

    def observe(self, name: str, value: float, labels: dict[str, str] | None = None) -> None:
        key = self._key(name, labels)
        with self._lock:
            self._hist_sum[key] += float(value)
            self._hist_count[key] += 1

    def set_gauge(self, name: str, value: float, labels: dict[str, str] | None = None) -> None:
        key = self._key(name, labels)
        with self._lock:
            self._gauges[key] = float(value)

    @staticmethod
    def _format_labels(labels: tuple[tuple[str, str], ...]) -> str:
        if not labels:
            return ""
        parts = []
        for k, v in labels:
            escaped = str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
            parts.append(f'{k}="{escaped}"')
        return "{" + ",".join(parts) + "}"

    def render_prometheus(self, extra_gauges: dict[str, Any] | None = None) -> str:
        lines: list[str] = []
        with self._lock:
            for (name, labels), val in sorted(self._counters.items()):
                lines.append(f"{name}{self._format_labels(labels)} {val}")
            for (name, labels), total in sorted(self._hist_sum.items()):
                count = self._hist_count[(name, labels)]
                lbl = self._format_labels(labels)
                lines.append(f"{name}_sum{lbl} {total:.6f}")
                lines.append(f"{name}_count{lbl} {count}")
            for (name, labels), val in sorted(self._gauges.items()):
                lines.append(f"{name}{self._format_labels(labels)} {val}")
        for key, val in sorted((extra_gauges or {}).items()):
            lines.append(f"{key} {val}")
        return "\n".join(lines) + ("\n" if lines else "")


metrics = MetricsRegistry()
