"""Per-node circuit breakers and lightweight in-process metrics.

A circuit breaker sits in front of every MySQL node (primary, each shard
primary, each shard replica). Connection-level failures trip it so requests
fail fast with HTTP 503 instead of hanging on TCP timeouts, and reads can be
redirected to a healthy replica. After ``CIRCUIT_RESET_SECONDS`` the breaker
goes HALF_OPEN and lets a single probe through; success closes it again.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field

from app.config import CIRCUIT_FAILURE_THRESHOLD, CIRCUIT_RESET_SECONDS

CLOSED = "CLOSED"
OPEN = "OPEN"
HALF_OPEN = "HALF_OPEN"


class NodeUnavailable(RuntimeError):
    """Raised when a node's circuit is open or it cannot be reached."""

    def __init__(self, node: str, reason: str = "unavailable"):
        super().__init__(f"{node} is {reason}")
        self.node = node
        self.reason = reason


class CircuitBreaker:
    def __init__(self, name: str, threshold: int = CIRCUIT_FAILURE_THRESHOLD, reset_after: float = CIRCUIT_RESET_SECONDS):
        self.name = name
        self.threshold = threshold
        self.reset_after = reset_after
        self._lock = threading.Lock()
        self._state = CLOSED
        self._failures = 0
        self._opened_at = 0.0
        self._probe_in_flight = False
        self.trips = 0
        self.last_error: str | None = None

    @property
    def state(self) -> str:
        with self._lock:
            self._maybe_half_open()
            return self._state

    def _maybe_half_open(self) -> None:
        if self._state == OPEN and time.monotonic() - self._opened_at >= self.reset_after:
            self._state = HALF_OPEN
            self._probe_in_flight = False

    def allow(self) -> bool:
        with self._lock:
            self._maybe_half_open()
            if self._state == CLOSED:
                return True
            if self._state == HALF_OPEN and not self._probe_in_flight:
                self._probe_in_flight = True
                return True
            return False

    def record_success(self) -> None:
        with self._lock:
            self._state = CLOSED
            self._failures = 0
            self._probe_in_flight = False

    def record_failure(self, error: str) -> None:
        with self._lock:
            self.last_error = error[:200]
            self._failures += 1
            if self._state == HALF_OPEN or self._failures >= self.threshold:
                if self._state != OPEN:
                    self.trips += 1
                self._state = OPEN
                self._opened_at = time.monotonic()
                self._probe_in_flight = False

    def force_open(self, error: str) -> None:
        with self._lock:
            self.last_error = error[:200]
            if self._state != OPEN:
                self.trips += 1
            self._state = OPEN
            self._opened_at = time.monotonic()

    def snapshot(self) -> dict:
        with self._lock:
            self._maybe_half_open()
            return {
                "state": self._state,
                "consecutive_failures": self._failures,
                "trips": self.trips,
                "last_error": self.last_error,
            }


@dataclass
class NodeMetrics:
    queries: int = 0
    errors: int = 0
    latencies_ms: deque = field(default_factory=lambda: deque(maxlen=512))

    def snapshot(self) -> dict:
        samples = sorted(self.latencies_ms)
        def pct(p: float) -> float | None:
            if not samples:
                return None
            return round(samples[min(len(samples) - 1, int(p * len(samples)))], 2)
        return {
            "queries": self.queries,
            "errors": self.errors,
            "p50_ms": pct(0.50),
            "p95_ms": pct(0.95),
        }


class Registry:
    """Holds breakers, metrics and routing counters for every node."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.breakers: dict[str, CircuitBreaker] = {}
        self.metrics: dict[str, NodeMetrics] = {}
        self.counters: dict[str, int] = {}
        self.replica_lag: dict[str, int | None] = {}
        self.events: deque = deque(maxlen=100)

    def breaker(self, node: str) -> CircuitBreaker:
        with self._lock:
            if node not in self.breakers:
                self.breakers[node] = CircuitBreaker(node)
                self.metrics[node] = NodeMetrics()
            return self.breakers[node]

    def observe(self, node: str, elapsed_ms: float, ok: bool) -> None:
        self.breaker(node)
        with self._lock:
            metrics = self.metrics[node]
            metrics.queries += 1
            if not ok:
                metrics.errors += 1
            metrics.latencies_ms.append(elapsed_ms)

    def incr(self, key: str, amount: int = 1) -> None:
        with self._lock:
            self.counters[key] = self.counters.get(key, 0) + amount

    def event(self, kind: str, message: str) -> None:
        with self._lock:
            self.events.appendleft({"ts": time.strftime("%H:%M:%S"), "kind": kind, "message": message})

    def snapshot(self) -> dict:
        with self._lock:
            names = list(self.breakers)
        return {
            name: {
                "circuit": self.breakers[name].snapshot(),
                "metrics": self.metrics[name].snapshot(),
                "replica_lag_seconds": self.replica_lag.get(name),
            }
            for name in names
        }


REGISTRY = Registry()
