"""Prometheus text exposition format 0.0.4, hand-written (no dependency).

Every label must declare its allowed values up front. Other values raise ValueError, so call
ids, text or any caller-supplied string can never become a label. All series for the allowed
combinations exist at zero from the start.
"""

from __future__ import annotations

import itertools
import math
import re
import threading
from collections.abc import Mapping, Sequence

_NAME = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")
_LABEL = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
Key = tuple[str, ...]


def _num(v: float) -> str:
    if math.isinf(v):
        return "+Inf" if v > 0 else "-Inf"
    if math.isnan(v):
        return "NaN"
    return str(int(v)) if v == int(v) and abs(v) < 1e15 else repr(float(v))


def _esc(s: str, quotes: bool = False) -> str:
    s = s.replace("\\", "\\\\").replace("\n", "\\n")
    return s.replace('"', '\\"') if quotes else s


class _Metric:
    kind = ""

    def __init__(
        self,
        name: str,
        help: str,
        labels: Mapping[str, Sequence[str]] | None = None,
        *,
        registry: Registry | None = None,
    ):
        if not _NAME.match(name):
            raise ValueError(f"bad metric name {name!r}")
        self.name, self.help = name, help
        self._allowed = {k: tuple(v) for k, v in (labels or {}).items()}
        for k in self._allowed:
            if not _LABEL.match(k) or k.startswith("__"):
                raise ValueError(f"bad label name {k!r}")
        self.labelnames = tuple(self._allowed)
        self._keys: list[Key] = list(itertools.product(*self._allowed.values()))
        self._lock = threading.Lock()
        if registry is not None:
            registry.register(self)

    def _key(self, labels: Mapping[str, str]) -> Key:
        if set(labels) != set(self.labelnames):
            raise ValueError(f"{self.name} needs labels {self.labelnames}, got {tuple(labels)}")
        for k, v in labels.items():
            if v not in self._allowed[k]:
                raise ValueError(f"{self.name}: label {k} value not allowed")
        return tuple(labels[k] for k in self.labelnames)

    def _fmt(self, key: Key, extra: str = "") -> str:
        parts = [f'{n}="{_esc(v, True)}"' for n, v in zip(self.labelnames, key, strict=True)]
        if extra:
            parts.append(extra)
        return "{" + ",".join(parts) + "}" if parts else ""

    def _samples(self) -> list[str]:
        raise NotImplementedError

    def render(self) -> str:
        with self._lock:
            lines = [f"# HELP {self.name} {_esc(self.help)}", f"# TYPE {self.name} {self.kind}"]
            return "\n".join(lines + self._samples()) + "\n"


class _Scalar(_Metric):
    def __init__(
        self,
        name: str,
        help: str,
        labels: Mapping[str, Sequence[str]] | None = None,
        *,
        registry: Registry | None = None,
    ):
        super().__init__(name, help, labels, registry=registry)
        self._values: dict[Key, float] = dict.fromkeys(self._keys, 0.0)

    def _samples(self) -> list[str]:
        return [f"{self.name}{self._fmt(k)} {_num(v)}" for k, v in self._values.items()]

    def _add(self, amount: float, labels: Mapping[str, str]) -> None:
        key = self._key(labels)
        with self._lock:
            self._values[key] += amount


class Counter(_Scalar):
    kind = "counter"

    def inc(self, amount: float = 1.0, **labels: str) -> None:
        if amount < 0:
            raise ValueError("a counter cannot go down")
        self._add(amount, labels)


class Gauge(_Scalar):
    kind = "gauge"

    def set(self, value: float, **labels: str) -> None:
        key = self._key(labels)
        with self._lock:
            self._values[key] = value

    def inc(self, amount: float = 1.0, **labels: str) -> None:
        self._add(amount, labels)

    def dec(self, amount: float = 1.0, **labels: str) -> None:
        self._add(-amount, labels)


class Histogram(_Metric):
    kind = "histogram"

    def __init__(
        self,
        name: str,
        help: str,
        labels: Mapping[str, Sequence[str]] | None = None,
        *,
        buckets: Sequence[float],
        registry: Registry | None = None,
    ):
        super().__init__(name, help, labels, registry=registry)
        self._bounds = tuple(sorted(buckets))
        self._counts = {k: [0] * len(self._bounds) for k in self._keys}  # per bucket, not cumulative
        self._sum = dict.fromkeys(self._keys, 0.0)
        self._n = dict.fromkeys(self._keys, 0)

    def observe(self, value: float, **labels: str) -> None:
        key = self._key(labels)
        with self._lock:
            for i, b in enumerate(self._bounds):
                if value <= b:
                    self._counts[key][i] += 1
                    break
            self._sum[key] += value
            self._n[key] += 1

    def _samples(self) -> list[str]:
        out: list[str] = []
        for key in self._keys:
            total = 0
            for b, c in zip(self._bounds, self._counts[key], strict=True):
                total += c
                out.append(f"{self.name}_bucket{self._fmt(key, f'le="{float(b)!r}"')} {total}")
            out.append(f"{self.name}_bucket{self._fmt(key, 'le="+Inf"')} {self._n[key]}")
            out.append(f"{self.name}_sum{self._fmt(key)} {_num(self._sum[key])}")
            out.append(f"{self.name}_count{self._fmt(key)} {self._n[key]}")
        return out


class Registry:
    def __init__(self) -> None:
        self._metrics: dict[str, _Metric] = {}

    def register(self, m: _Metric) -> None:
        if m.name in self._metrics:
            raise ValueError(f"duplicate metric {m.name}")
        self._metrics[m.name] = m

    def render(self) -> str:
        return "".join(m.render() for m in self._metrics.values())
