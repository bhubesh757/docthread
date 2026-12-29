from __future__ import annotations

import fakeredis
import pytest

from docthread.core.models import Answer, Citation, Principal
from docthread.observability.metrics import REGISTRY
from docthread.performance.cache import AnswerCache, MemoryCacheBackend, RedisCacheBackend, normalise


def _ans(text: str = "The late fee is 2% [c_1].", **kw) -> Answer:
    return Answer(
        answer=text,
        citations=[Citation(chunk_id="c_1", source="billing.md", label="billing.md")],
        request_id="req_old",
        latency_ms=12.0,
        **kw,
    )


@pytest.fixture
def cache(c, clock) -> AnswerCache:
    return AnswerCache(c, backend=MemoryCacheBackend(clock=clock), clock=clock)


def test_normalise() -> None:
    assert normalise("  What IS the   late fee?? ") == "what is the late fee"


def test_exact_hit_marks_cached_and_drops_request_fields(cache, member) -> None:
    assert cache.get("What is the late fee?", member) is None
    cache.put("What is the late fee?", member, _ans())
    hit = cache.get("what is the LATE fee", member)
    assert hit is not None and hit.cached and hit.answer.startswith("The late fee")
    assert hit.request_id == "" and hit.latency_ms == 0.0
    assert hit.trace[-1] == {"step": "cache", "layer": "exact"}


def test_semantic_hit(cache, member) -> None:
    cache.put("What is the late fee for unpaid bills?", member, _ans())
    # "the" is a stopword, so the hash embeddings are identical although the strings differ
    hit = cache.get("What is the late fee for the unpaid bills?", member)
    assert hit is not None and hit.trace[-1]["layer"] == "semantic" and hit.trace[-1]["similarity"] >= 0.95
    assert cache.get("How do I dispute a bill?", member) is None


def test_semantic_layer_can_be_strict(cache, member) -> None:
    cache.threshold = 1.01
    cache.put("What is the late fee for unpaid bills?", member, _ans())
    assert cache.get("What is the late fee for the unpaid bills?", member) is None


def test_tenant_and_group_separation(cache, member) -> None:
    cache.put("What is the late fee?", member, _ans())
    other_tenant = Principal(user_id="u1", tenant_id="t2", role="member", groups=["public"])
    crew = Principal(user_id="u2", tenant_id="t1", role="member", groups=["field-crew"])
    admin = Principal(user_id="u3", tenant_id="t1", role="admin")
    for p in (other_tenant, crew, admin):
        assert cache.get("What is the late fee?", p) is None
    same_view = Principal(user_id="u9", tenant_id="t1", role="viewer", groups=[])
    assert cache.get("What is the late fee?", same_view) is not None  # same tenant + same visible groups


def test_invalidate_tenant(cache, member) -> None:
    other = Principal(user_id="u1", tenant_id="t10", role="member", groups=["public"])
    cache.put("What is the late fee?", member, _ans())
    cache.put("What is the late fee?", other, _ans())
    cache.invalidate_tenant("t1")
    assert cache.get("What is the late fee?", member) is None
    assert cache.get("What is the late fee for the bill", member) is None  # semantic index gone too
    assert cache.get("What is the late fee?", other) is not None  # t10 is not t1


def test_ttl_expiry(cache, member, clock) -> None:
    cache.put("What is the late fee?", member, _ans())
    clock.advance(cache.ttl_s - 1)
    assert cache.get("What is the late fee?", member) is not None
    clock.advance(2)
    assert cache.get("What is the late fee?", member) is None


@pytest.mark.parametrize(
    "answer", [_ans(refused=True), _ans(grounded=False), _ans(route="web"), _ans(cached=True)]
)
def test_not_cached(cache, member, answer) -> None:
    cache.put("q one", member, answer)
    assert cache.get("q one", member) is None


def test_lru_bound(c, member, clock) -> None:
    cache = AnswerCache(c, backend=MemoryCacheBackend(max_entries=2, clock=clock))
    for q in ("alpha question", "beta question", "gamma question"):
        cache.put(q, member, _ans())
    cache.semantic = False
    assert cache.get("alpha question", member) is None
    assert cache.get("gamma question", member) is not None


def test_metrics(cache, member) -> None:
    before = REGISTRY.get_sample_value("docthread_cache_requests_total", {"result": "hit"}) or 0
    cache.put("metric q", member, _ans())
    cache.get("metric q", member)
    assert REGISTRY.get_sample_value("docthread_cache_requests_total", {"result": "hit"}) == before + 1


def test_redis_backend(c, member) -> None:
    cache = AnswerCache(c, backend=RedisCacheBackend(client=fakeredis.FakeRedis()))
    cache.put("What is the late fee for unpaid bills?", member, _ans())
    assert cache.get("what is the late fee for unpaid bills", member).cached
    assert cache.get("What is the late fee for the unpaid bills?", member).trace[-1]["layer"] == "semantic"
    cache.invalidate_tenant("t1")
    assert cache.get("What is the late fee for unpaid bills?", member) is None


def test_container_uses_answer_cache(c) -> None:
    assert isinstance(c.cache, AnswerCache)
