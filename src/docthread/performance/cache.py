"""Answer cache with an exact layer and a semantic layer (course branch 15).

Exact:    sha256(normalised question | tenant | sorted visible groups | prompt ref) -> answer
Semantic: same tenant + groups + prompt scope; reuse an answer whose question embedding has
          cosine >= DOCTHREAD_SEMANTIC_CACHE_THRESHOLD with the new question.

Tenant and groups are part of every key, so a viewer never receives an answer that was built from
documents only an admin could see. Ingestion calls invalidate_tenant() after every write.
Backends: in-memory LRU (default) or Redis when DOCTHREAD_REDIS_URL is set (shared by all API pods).
Metric: docthread_cache_requests_total{result="hit"|"miss"} counts lookups only (the Grafana hit-rate panel
divides hits by all lookups); which layer hit is recorded in the answer trace.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from docthread.core.models import Answer, Principal, sha256
from docthread.observability.metrics import CACHE
from docthread.providers.embeddings import cosine

SKIP_ROUTES = frozenset({"web"})  # fresh public data must not be served from cache


def normalise(question: str) -> str:
    q = re.sub(r"\s+", " ", (question or "").strip().lower())
    return q.rstrip(" ?!.")


class MemoryCacheBackend:
    """Process-local LRU with per-entry expiry. Good for one API pod and for tests."""

    def __init__(self, max_entries: int = 2000, clock: Callable[[], float] = time.time) -> None:
        self.max_entries = max_entries
        self.clock = clock
        self._data: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._sem: dict[str, OrderedDict[str, list[float]]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> str | None:
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return None
            expires, value = item
            if expires <= self.clock():
                self._data.pop(key, None)
                return None
            self._data.move_to_end(key)
            return value

    def set(self, key: str, value: str, ttl_s: int) -> None:
        with self._lock:
            self._data[key] = (self.clock() + ttl_s, value)
            self._data.move_to_end(key)
            while len(self._data) > self.max_entries:
                self._data.popitem(last=False)

    def sem_add(self, scope: str, key: str, embedding: list[float], ttl_s: int) -> None:
        with self._lock:
            index = self._sem.setdefault(scope, OrderedDict())
            index[key] = embedding
            while len(index) > self.max_entries:
                index.popitem(last=False)

    def sem_items(self, scope: str) -> list[tuple[str, list[float]]]:
        with self._lock:
            return list(self._sem.get(scope, {}).items())

    def delete_prefix(self, prefix: str) -> int:
        with self._lock:
            doomed = [k for k in self._data if k.startswith(prefix)]
            for k in doomed:
                del self._data[k]
            for scope in [s for s in self._sem if s.startswith(prefix)]:
                del self._sem[scope]
            return len(doomed)


class RedisCacheBackend:
    """Shared cache in Redis. Values use SETEX; the semantic index is one hash per scope."""

    def __init__(self, url: str | None = None, client: Any = None) -> None:
        if client is None:
            import redis  # lazy: optional extra

            client = redis.Redis.from_url(url or "redis://localhost:6379/0")
        self.r = client

    def get(self, key: str) -> str | None:
        value = self.r.get(key)
        return value.decode() if isinstance(value, bytes) else value

    def set(self, key: str, value: str, ttl_s: int) -> None:
        self.r.setex(key, ttl_s, value)

    def sem_add(self, scope: str, key: str, embedding: list[float], ttl_s: int) -> None:
        pipe = self.r.pipeline()
        pipe.hset(scope, key, json.dumps(embedding))
        pipe.expire(scope, ttl_s)
        pipe.execute()

    def sem_items(self, scope: str) -> list[tuple[str, list[float]]]:
        out = []
        for k, v in self.r.hgetall(scope).items():
            key = k.decode() if isinstance(k, bytes) else k
            out.append((key, json.loads(v)))
        return out

    def delete_prefix(self, prefix: str) -> int:
        keys = list(self.r.scan_iter(match=prefix + "*", count=500))
        if keys:
            self.r.delete(*keys)
        return len(keys)


class AnswerCache:
    """CachePort implementation used by the ask pipeline."""

    def __init__(self, c: Any, *, backend: Any = None, clock: Callable[[], float] = time.time) -> None:
        self.c = c
        s = c.settings
        self.ttl_s = int(s.cache_ttl_s)
        self.threshold = float(s.semantic_cache_threshold)
        self.semantic = bool(getattr(s, "semantic_cache_enabled", True))
        if backend is None:
            if s.redis_url:
                backend = RedisCacheBackend(s.redis_url)
            else:
                backend = MemoryCacheBackend(int(getattr(s, "cache_max_entries", 2000) or 2000), clock)
        self.backend = backend

    # ------------------------------------------------------------------ keys
    def _groups(self, principal: Principal) -> list[str]:
        if principal.role in ("owner", "admin"):
            return ["*"]
        return principal.visible_groups()

    def _scope(self, principal: Principal) -> str:
        groups = ",".join(sorted(self._groups(principal)))
        scope_hash = sha256(f"{principal.tenant_id}|{groups}|{self.c.settings.answer_prompt}")[:24]
        return f"docthread:cache:{principal.tenant_id}:{scope_hash}"

    def key(self, question: str, principal: Principal) -> str:
        groups = ",".join(sorted(self._groups(principal)))
        digest = sha256(
            f"{normalise(question)}|{principal.tenant_id}|{groups}|{self.c.settings.answer_prompt}"
        )
        return f"docthread:cache:{principal.tenant_id}:x:{digest}"

    # ------------------------------------------------------------------ CachePort
    def get(self, question: str, principal: Principal) -> Answer | None:
        raw = self.backend.get(self.key(question, principal))
        if raw is not None:
            CACHE.labels("hit").inc()
            return self._load(raw, "exact")
        if self.semantic:
            hit = self._semantic_lookup(question, principal)
            if hit is not None:
                CACHE.labels("hit").inc()
                return hit
        CACHE.labels("miss").inc()
        return None

    def _semantic_lookup(self, question: str, principal: Principal) -> Answer | None:
        items = self.backend.sem_items(self._scope(principal) + ":sem")
        if not items:
            return None
        vec = self.c.embedder.embed([normalise(question)])[0]
        best_key, best = None, -1.0
        for key, emb in items:
            sim = cosine(vec, emb)
            if sim > best:
                best_key, best = key, sim
        if best_key is None or best < self.threshold:
            return None
        raw = self.backend.get(best_key)
        return self._load(raw, "semantic", round(best, 4)) if raw is not None else None

    def put(self, question: str, principal: Principal, answer: Answer) -> None:
        if answer.refused or not answer.grounded or answer.cached or answer.route in SKIP_ROUTES:
            return
        key = self.key(question, principal)
        body = answer.model_dump(exclude={"request_id", "session_id", "latency_ms"})
        self.backend.set(key, json.dumps(body, default=str), self.ttl_s)
        if self.semantic:
            vec = self.c.embedder.embed([normalise(question)])[0]
            self.backend.sem_add(self._scope(principal) + ":sem", key, vec, self.ttl_s)

    def invalidate_tenant(self, tenant_id: str) -> None:
        """Drop every cached answer of the tenant. Called by ingestion after any write."""
        self.backend.delete_prefix(f"docthread:cache:{tenant_id}:")

    @staticmethod
    def _load(raw: str, layer: str, similarity: float | None = None) -> Answer:
        ans = Answer.model_validate_json(raw)
        ans.cached = True
        info: dict[str, Any] = {"step": "cache", "layer": layer}
        if similarity is not None:
            info["similarity"] = similarity
        ans.trace = [*ans.trace, info]
        return ans
