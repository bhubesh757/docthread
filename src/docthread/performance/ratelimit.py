"""Per-key token-bucket rate limiting (course branch 15 and docs/18-reliability.md).

Each key (for example "user:<tenant>:<user>" or "ip:<addr>") owns a bucket of `limit` tokens that refills
at limit/60 tokens per second. A request takes one token; an empty bucket raises RateLimited with
retry_after_s, which the API turns into HTTP 429 + Retry-After.

Memory backend for one process; Redis backend (WATCH/MULTI, so it is atomic across API pods) when
DOCTHREAD_REDIS_URL is set.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable
from typing import Any

from docthread.core.errors import RateLimited
from docthread.observability.metrics import RATE_LIMITED


def _take(
    tokens: float, last: float, now: float, capacity: float, rate: float, cost: float
) -> tuple[float, bool]:
    """Refill since `last`, then try to take `cost`. Returns (tokens after, allowed)."""
    tokens = min(capacity, tokens + max(0.0, now - last) * rate)
    if tokens >= cost:
        return tokens - cost, True
    return tokens, False


class MemoryBuckets:
    def __init__(self, clock: Callable[[], float], max_keys: int = 100_000) -> None:
        self.clock = clock
        self.max_keys = max_keys
        self._b: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def take(self, key: str, capacity: float, rate: float, cost: float) -> tuple[float, bool]:
        now = self.clock()
        with self._lock:
            tokens, last = self._b.get(key, (capacity, now))
            tokens, ok = _take(tokens, last, now, capacity, rate, cost)
            if len(self._b) >= self.max_keys and key not in self._b:
                self._b.clear()  # crude memory cap: a burst of unique keys only resets buckets
            self._b[key] = (tokens, now)
            return tokens, ok


class RedisBuckets:
    def __init__(self, client: Any, clock: Callable[[], float]) -> None:
        self.r = client
        self.clock = clock

    def take(self, key: str, capacity: float, rate: float, cost: float) -> tuple[float, bool]:
        import redis  # lazy

        rkey = f"docthread:rl:{key}"
        for _ in range(20):  # optimistic concurrency: retry if another pod touched the key
            with self.r.pipeline() as pipe:
                try:
                    pipe.watch(rkey)
                    raw = pipe.hgetall(rkey)
                    now = self.clock()
                    tokens = float(raw.get(b"tokens", raw.get("tokens", capacity)))
                    last = float(raw.get(b"ts", raw.get("ts", now)))
                    tokens, ok = _take(tokens, last, now, capacity, rate, cost)
                    pipe.multi()
                    pipe.hset(rkey, mapping={"tokens": tokens, "ts": now})
                    pipe.expire(rkey, max(60, int(capacity / rate) + 60))
                    pipe.execute()
                    return tokens, ok
                except redis.WatchError:
                    continue
        return 0.0, False


class RateLimiter:
    def __init__(self, c: Any, *, clock: Callable[[], float] = time.time, client: Any = None) -> None:
        self.c = c
        self.default_limit = int(c.settings.rate_limit_per_minute)
        if client is None and c.settings.redis_url:
            import redis  # lazy

            client = redis.Redis.from_url(c.settings.redis_url)
        self.buckets: Any = RedisBuckets(client, clock) if client is not None else MemoryBuckets(clock)

    def hit(self, key: str, limit: int | None = None, cost: float = 1.0, kind: str = "requests") -> int:
        """Take `cost` tokens from the key's bucket. Returns tokens left; raises RateLimited when empty."""
        capacity = float(limit or self.default_limit)
        if capacity <= 0:
            return 0
        rate = capacity / 60.0
        tokens, ok = self.buckets.take(key, capacity, rate, cost)
        if not ok:
            RATE_LIMITED.labels(kind).inc()
            retry_after = max(1, math.ceil((cost - tokens) / rate))
            raise RateLimited(
                f"rate limit of {int(capacity)}/minute reached",
                retry_after_s=retry_after,
                details={"limit_per_minute": int(capacity), "retry_after_s": retry_after},
            )
        return int(tokens)
