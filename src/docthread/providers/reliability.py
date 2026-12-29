"""Retries with jittered exponential backoff, timeouts and a circuit breaker (course section 18)."""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from typing import TypeVar

from docthread.core.errors import CircuitOpen, ProviderError

T = TypeVar("T")


def retry(
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    base_delay: float = 0.25,
    max_delay: float = 4.0,
    retry_on: tuple[type[BaseException], ...] = (ProviderError, TimeoutError, ConnectionError),
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Call fn, retrying transient failures. Full jitter keeps a fleet of clients from retrying in step."""
    last: BaseException | None = None
    for attempt in range(attempts):
        try:
            return fn()
        except CircuitOpen:
            raise
        except retry_on as exc:  # noqa: PERF203
            last = exc
            if attempt == attempts - 1:
                break
            sleep(random.uniform(0, min(max_delay, base_delay * 2**attempt)))
    assert last is not None
    raise last


class CircuitBreaker:
    """closed -> open after N failures in a row -> half-open after cooldown -> closed on one success."""

    def __init__(
        self,
        name: str,
        failure_threshold: int = 5,
        cooldown_s: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self.failure_threshold = failure_threshold
        self.cooldown_s = cooldown_s
        self.clock = clock
        self.failures = 0
        self.opened_at: float | None = None
        self._lock = threading.Lock()

    def _publish(self) -> None:
        try:
            from docthread.observability.metrics import CIRCUIT_STATE

            CIRCUIT_STATE.labels(self.name).set({"closed": 0, "half-open": 1, "open": 2}[self.state])
        except Exception:  # noqa: BLE001, S110 - metrics must never break a model call
            pass

    def record_failure(self) -> None:
        with self._lock:
            self.failures += 1
            if self.failures >= self.failure_threshold or self.state == "half-open":
                self.opened_at = self.clock()
        self._publish()

    def record_success(self) -> None:
        with self._lock:
            self.failures = 0
            self.opened_at = None
        self._publish()

    @property
    def state(self) -> str:
        if self.opened_at is None:
            return "closed"
        if self.clock() - self.opened_at >= self.cooldown_s:
            return "half-open"
        return "open"

    def call(self, fn: Callable[[], T]) -> T:
        if self.state == "open":
            raise CircuitOpen(f"circuit '{self.name}' is open", details={"provider": self.name})
        try:
            result = fn()
        except Exception:
            self.record_failure()
            raise
        self.record_success()
        return result
