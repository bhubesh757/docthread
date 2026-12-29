"""Tests for the spine: models, text, BM25, memory store, prompts, answerer, providers, reliability."""

from __future__ import annotations

import pytest

from docthread.config import Settings
from docthread.container import DocThread
from docthread.core.errors import CircuitOpen, ProviderError
from docthread.core.models import Chunk, Principal, ScoredChunk, SearchFilter
from docthread.core.text import count_tokens, overlap_ratio, terms
from docthread.generation.answerer import IDK, Answerer, GenerationInput, build_context
from docthread.observability import metrics as m
from docthread.prompts.registry import PromptRegistry
from docthread.providers.embeddings import HashEmbedder, cosine
from docthread.providers.llm import FakeLLM, ResilientLLM, _anthropic_content, parse_json, price
from docthread.providers.reliability import CircuitBreaker, retry
from docthread.retrieval.bm25 import BM25Index
from docthread.vectorstores.memory import MemoryVectorStore

EMB = HashEmbedder(64)


def chunk(cid: str, text: str, tenant: str = "t1", groups: list[str] | None = None, **meta) -> Chunk:
    return Chunk(
        id=cid,
        text=text,
        source=meta.pop("source", "doc.md"),
        tenant_id=tenant,
        groups=groups or ["public"],
        metadata=meta,
        embedding=EMB.embed_one(text),
    )


def test_terms_drop_stopwords_and_long_plurals():
    assert terms("What are the late charges for bills?") == ["late", "charge", "bill"]
    assert count_tokens("abcd" * 10) == 10
    assert overlap_ratio("late fee", "a late fee applies") == 1.0


def test_search_filter_tenant_groups_and_pages():
    c = chunk("c1", "x", groups=["field-crew"], page=3, file_type="pdf")
    assert not SearchFilter(tenant_id="t2", groups=["field-crew"]).matches(c)
    assert not SearchFilter(tenant_id="t1", groups=["public"]).matches(c)
    assert SearchFilter(tenant_id="t1", groups=["*"]).matches(c)
    assert SearchFilter(
        tenant_id="t1", groups=["field-crew"], page_min=2, page_max=3, file_types=["pdf"]
    ).matches(c)
    assert not SearchFilter(tenant_id="t1", groups=["field-crew"], page_min=4).matches(c)


def test_hash_embedder_is_deterministic_and_normalised():
    a, b = EMB.embed(["late payment fee", "late payment fee"])
    assert a == b and abs(cosine(a, a) - 1.0) < 1e-9
    assert cosine(a, EMB.embed_one("late fee for payments")) > cosine(a, EMB.embed_one("wind gust limits"))


def test_memory_store_isolates_tenants_and_persists(tmp_path):
    path = tmp_path / "v.json"
    s = MemoryVectorStore(str(path))
    s.upsert([chunk("a", "late fee policy"), chunk("b", "late fee policy", tenant="t2")])
    hits = s.search(EMB.embed_one("late fee"), 5, SearchFilter(tenant_id="t1"))
    assert [h.chunk.id for h in hits] == ["a"]
    assert MemoryVectorStore(str(path)).health()["chunks"] == 2
    assert s.delete(tenant_id="t1", source="doc.md") == 1
    assert s.list_sources("t2")[0]["chunks"] == 1
    with pytest.raises(ValueError):
        s.upsert([Chunk(id="x", text="t", source="s", tenant_id="t1")])


def test_bm25_ranks_and_filters():
    idx = BM25Index()
    idx.add(
        [
            chunk("a", "late fee of 2 percent"),
            chunk("b", "wind gusts stop line work"),
            chunk("c", "late fee", tenant="t2"),
        ]
    )
    hits = idx.search("late fee", 5, SearchFilter(tenant_id="t1"))
    assert [h.chunk.id for h in hits] == ["a"]
    assert idx.remove(tenant_id="t1") == 2 and len(idx) == 1


def test_prompt_registry_versions():
    r = PromptRegistry()
    assert r.get("answer").ref == "answer@v2"
    assert r.get("answer@v1").version == "v1"
    msgs = r.get("answer@v2").render(question="Q?", context="[c1] text", history="")
    assert "Q?" in msgs[1]["content"]


def test_answerer_cites_only_retrieved_chunks_and_refuses():
    a = Answerer(FakeLLM(), PromptRegistry())
    sc = [ScoredChunk(chunk=chunk("c1", "A late fee of 2% is charged after 30 days."), score=0.9)]
    ans = a.generate(GenerationInput(question="When is a late fee charged?", chunks=sc))
    assert [c.chunk_id for c in ans.citations] == ["c1"] and not ans.refused
    idk = a.generate(GenerationInput(question="Who won the cricket match?", chunks=sc))
    assert idk.refused and idk.answer == IDK
    assert a.generate(GenerationInput(question="x", chunks=[])).refused


def test_answerer_stream_yields_tokens_then_sources():
    a = Answerer(FakeLLM(), PromptRegistry())
    sc = [ScoredChunk(chunk=chunk("c1", "Bills are due 21 days after the issue date."), score=0.9)]
    events = list(a.stream(GenerationInput(question="When are bills due?", chunks=sc)))
    assert events[0].type == "token" and events[-1].type == "sources"
    assert events[-1].data[0]["chunk_id"] == "c1"


def test_build_context_respects_budget():
    sc = [ScoredChunk(chunk=chunk(f"c{i}", "word " * 200), score=1.0) for i in range(5)]
    _, kept = build_context(sc, 120)
    assert len(kept) == 1


def test_retry_and_circuit_breaker():
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise ProviderError("x")
        return "ok"

    assert retry(flaky, attempts=3, sleep=lambda _: None) == "ok"
    now = [0.0]
    cb = CircuitBreaker("m", failure_threshold=2, cooldown_s=10, clock=lambda: now[0])
    for _ in range(2):
        with pytest.raises(ProviderError):
            cb.call(lambda: (_ for _ in ()).throw(ProviderError("down")))
    assert cb.state == "open"
    with pytest.raises(CircuitOpen):
        cb.call(lambda: "x")
    now[0] = 11
    assert cb.state == "half-open" and cb.call(lambda: "ok") == "ok" and cb.state == "closed"


def test_resilient_llm_falls_back_and_records_metrics():
    primary, backup = FakeLLM(fail_times=10), FakeLLM()
    primary.name = "primary"
    backup.name = "backup"
    before = m.LLM_FALLBACKS.labels("primary", "backup")._value.get()
    llm = ResilientLLM([primary, backup], max_retries=1, sleep=lambda _: None)
    out = llm.complete([{"role": "user", "content": "hi"}], task="chat")
    assert out.text and llm.last_model == "backup"
    assert m.LLM_FALLBACKS.labels("primary", "backup")._value.get() == before + 1
    with pytest.raises(ProviderError):
        ResilientLLM([FakeLLM(fail_times=10)], max_retries=0).complete([{"role": "user", "content": "x"}])


def test_parse_json_price_and_anthropic_content():
    assert parse_json('sure: {"a": 1} done') == {"a": 1}
    with pytest.raises(ProviderError):
        parse_json("no json")
    assert price("gpt-4o-mini", 1_000_000, 0) == 0.15
    blocks = _anthropic_content(
        [
            {"type": "text", "text": "hi"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}},
        ]
    )
    assert blocks[1]["source"] == {"type": "base64", "media_type": "image/png", "data": "QUJD"}


def test_pipeline_degrades_when_all_models_fail(tmp_path):
    s = Settings(env="test", mode="mock", data_dir=str(tmp_path), database_url="sqlite:///:memory:")
    c = DocThread(s, llm=ResilientLLM([FakeLLM(fail_times=10_000)], max_retries=0))
    p = Principal(user_id="u1", tenant_id="t1", role="admin", groups=["public"])
    c.ingestor.ingest_bytes(b"# Fees\nA late fee of 2% is charged after 30 days.", "fees.md", p)
    ans = c.pipeline.ask("When is a late fee charged?", p)
    assert ans.answer  # never a 500: a degraded or cached answer comes back


def test_percent_of_goes_to_calculator():
    from docthread.agents.calculator import extract_expression, safe_eval

    assert safe_eval(extract_expression("What is 18% of 2450?")) == 441
    assert FakeLLM()._t_route([], {"question": "What is 18% of 2450?"})["route"] == "calculator"


def test_fake_answer_prefers_rows_with_the_asked_code():
    table = (
        "| Code | Meaning |\n|---|---|\n| E-101 | Meter lost network connection |\n| E-204 | Out of range |"
    )
    out = FakeLLM()._t_answer(
        [], {"question": "What does error code E-101 mean?", "chunks": [{"id": "c1", "text": table}]}
    )
    assert out["answer"].startswith("| E-101 | Meter lost network connection")
