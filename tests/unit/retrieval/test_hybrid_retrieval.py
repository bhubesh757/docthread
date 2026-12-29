from __future__ import annotations

import sys
import types

import pytest
from docthread_retrieval_samples import build_container, load_samples, make_chunks

from docthread.core.models import Chunk, Principal, ScoredChunk, SearchFilter
from docthread.observability.metrics import TOP_SCORE
from docthread.providers.llm import FakeLLM
from docthread.retrieval.hybrid import HybridRetriever, interleave, rrf_merge, union
from docthread.retrieval.rerank import (
    CrossEncoderReranker,
    LexicalReranker,
    LLMReranker,
    NoReranker,
    build_reranker,
    local_bm25,
)


def sc(cid: str, score: float = 1.0, retriever: str = "vector", text: str = "x") -> ScoredChunk:
    return ScoredChunk(
        chunk=Chunk(id=cid, text=text, source=f"{cid}.md", tenant_id="t1"), score=score, retriever=retriever
    )


# ---------------------------------------------------------------- RRF maths
def test_rrf_scores_are_weighted_reciprocal_ranks():
    vec = [sc("a"), sc("b"), sc("c")]
    kw = [sc("b", retriever="bm25"), sc("d", retriever="bm25")]
    fused = rrf_merge([(vec, 1.0), (kw, 1.0)], rrf_k=60)
    scores = {x.chunk.id: x.score for x in fused}
    assert scores["b"] == pytest.approx(1 / 62 + 1 / 61, abs=1e-6)
    assert scores["a"] == pytest.approx(1 / 61, abs=1e-6)
    assert scores["d"] == pytest.approx(1 / 62, abs=1e-6)
    assert [x.chunk.id for x in fused][0] == "b"
    assert fused[0].retriever == "bm25+vector"
    assert [x.rank for x in fused] == [1, 2, 3, 4]


def test_rrf_weights_change_the_order():
    vec = [sc("a"), sc("b")]
    kw = [sc("b", retriever="bm25"), sc("a", retriever="bm25")]
    assert rrf_merge([(vec, 2.0), (kw, 1.0)])[0].chunk.id == "a"
    assert rrf_merge([(vec, 1.0), (kw, 2.0)])[0].chunk.id == "b"
    only_vec = rrf_merge([(vec, 1.0), (kw, 0.0)])
    assert [x.chunk.id for x in only_vec] == ["a", "b"]


def test_union_keeps_best_and_interleave_round_robins():
    l1 = [sc("a", 0.5), sc("b", 0.4)]
    l2 = [sc("c", 0.9), sc("a", 0.7)]
    assert [x.chunk.id for x in union([l1, l2])] == ["c", "a", "b"]
    assert union([l1, l2])[1].score == 0.7
    assert [x.chunk.id for x in interleave([l1, l2])] == ["a", "c", "b"]


def test_bm25_weight_zero_matches_vector_order(tmp_path, principal):
    c = build_container(tmp_path, bm25_weight=0.0, reranker="none")
    load_samples(c)
    flt = c.search_filter(principal)
    q = "late fee unpaid balance"
    vec = c.store.search(c.embedder.embed([q])[0], 20, flt)
    got = c.retriever.retrieve(q, flt, k=5, transform="none")
    assert [x.chunk.id for x in got.chunks] == [x.chunk.id for x in vec[:5]]


# ---------------------------------------------------------------- retrieval end to end
def test_retrieve_finds_the_right_chunk_and_records_metrics(container, principal):
    before = TOP_SCORE._sum.get()
    r = container.retriever.retrieve("How much is the late fee?", container.search_filter(principal))
    assert r.chunks[0].chunk.source == "billing-policy.md"
    assert "late fee" in r.chunks[0].chunk.text.lower()
    assert len(r.chunks) <= container.settings.top_k
    assert [t["step"] for t in r.trace][:1] == ["transform"]
    assert any(t["step"] == "rerank" for t in r.trace)
    assert TOP_SCORE._sum.get() > before


def test_tenant_isolation(container, principal):
    make_chunks(container, "t2", {"secret.md": "The late fee for tenant two is 99 dollars and secret."})
    for transform in ("none", "multi-query", "hyde", "decompose", "rewrite"):
        r = container.retriever.retrieve(
            "late fee secret dollars", container.search_filter(principal), transform=transform
        )
        assert all(x.chunk.tenant_id == "t1" for x in r.chunks)
    other = Principal(user_id="x", tenant_id="t2", groups=["public"])
    r2 = container.retriever.retrieve("late fee", container.search_filter(other))
    assert {x.chunk.source for x in r2.chunks} == {"secret.md"}


def test_group_isolation(container, principal, crew):
    q = "wind gusts overhead line work lightning"
    public = container.retriever.retrieve(q, container.search_filter(principal), k=10)
    assert all(x.chunk.source != "field-crew-safety.md" for x in public.chunks)
    crew_r = container.retriever.retrieve(q, container.search_filter(crew))
    assert crew_r.chunks[0].chunk.source == "field-crew-safety.md"
    admin = Principal(user_id="a", tenant_id="t1", role="admin")
    assert (
        container.retriever.retrieve(q, container.search_filter(admin)).chunks[0].chunk.source
        == "field-crew-safety.md"
    )


def test_source_filter(container, principal):
    flt = container.search_filter(principal, sources=["hardship-plan.md"])
    r = container.retriever.retrieve("late fee", flt)
    assert r.chunks and {x.chunk.source for x in r.chunks} == {"hardship-plan.md"}


def test_parent_document_expansion(container, principal):
    flt = container.search_filter(principal)
    plain = container.retriever.retrieve("direct debit discount", flt, k=1, transform="none")
    expanded = container.retriever.retrieve("direct debit discount", flt, k=1, transform="none", expand=True)
    hit = expanded.chunks[0]
    assert hit.chunk.id == plain.chunks[0].chunk.id
    assert len(hit.chunk.text) > len(plain.chunks[0].chunk.text)
    assert hit.chunk.metadata["expanded_with"]
    assert plain.chunks[0].chunk.text in hit.chunk.text


def test_expansion_never_crosses_groups(container, crew, principal):
    make_chunks(
        container,
        "t1",
        {"mixed.md": "Alpha intro public.\n\nBravo secret crew note.\n\nCharlie public end."},
        None,
    )
    # make the middle chunk crew-only
    for ch in container.store.iter_chunks("t1"):
        if ch.source == "mixed.md" and ch.metadata["chunk_index"] == 1:
            ch.groups = ["field-crew"]
    r = container.retriever.retrieve(
        "Alpha intro public",
        container.search_filter(principal, sources=["mixed.md"]),
        k=1,
        transform="none",
        expand=True,
    )
    assert "Bravo" not in r.chunks[0].chunk.text


# ---------------------------------------------------------------- transforms
def test_transforms(container, principal):
    t = container.retriever.transformer
    assert t.plan("late fee", "none").queries == ["late fee"]
    mq = t.plan("How much is the late fee?", "multi-query")
    assert mq.queries[0] == "How much is the late fee?" and len(mq.queries) == 3 and mq.combine == "union"
    hy = t.plan("How much is the late fee?", "hyde")
    assert hy.queries == ["How much is the late fee?"] and hy.embed_texts[0].startswith("The answer to")
    dc = t.plan("What is the late fee and how do I dispute a bill?", "decompose")
    assert len(dc.queries) == 2 and dc.combine == "interleave"
    rw = t.plan(
        "what is the cap for it?", "rewrite", [{"role": "user", "content": "Tell me about the late fee"}]
    )
    assert "late" in rw.queries[0] and "fee" in rw.queries[0]
    assert t.plan("x", "unknown-transform").transform == "none"


def test_hyde_embeds_the_passage(container, principal):
    seen: list[str] = []
    real = container.embedder.embed

    def spy(texts):
        seen.extend(texts)
        return real(texts)

    container.embedder.embed = spy
    container.retriever.retrieve("late fee", container.search_filter(principal), transform="hyde")
    assert any(s.startswith("The answer to") for s in seen)


def test_decompose_covers_each_sub_question(container, principal):
    r = container.retriever.retrieve(
        "What is the late fee cap and how often are hardship customers reviewed?",
        container.search_filter(principal),
        transform="decompose",
        reranker="none",
    )
    sources = [x.chunk.source for x in r.chunks[:2]]
    assert "billing-policy.md" in sources and "hardship-plan.md" in sources


def test_transform_falls_back_when_llm_fails(tmp_path, principal):
    c = build_container(tmp_path, overrides={"llm": FakeLLM(fail_times=100)})
    load_samples(c)
    plan = c.retriever.transformer.plan("late fee", "rewrite")
    assert plan.queries == ["late fee"] and plan.note.startswith("fallback")
    r = c.retriever.retrieve("late fee", c.search_filter(principal), transform="multi-query", reranker="llm")
    assert r.queries == ["late fee"] and r.chunks


# ---------------------------------------------------------------- rerankers
def test_none_reranker_keeps_order():
    items = [sc("a", 0.1), sc("b", 0.9)]
    out, _ = NoReranker().rerank("q", items)
    assert [x.chunk.id for x in out] == ["a", "b"] and [x.rank for x in out] == [1, 2]


def test_lexical_reranker_prefers_overlap():
    items = [
        sc("a", 0.03, text="weather and wind"),
        sc("b", 0.01, text="late fee is two percent of the balance"),
    ]
    out, _ = LexicalReranker().rerank("late fee percent", items)
    assert out[0].chunk.id == "b" and 0 <= out[1].score <= out[0].score <= 1


def test_local_bm25_zero_for_no_overlap():
    assert local_bm25("late fee", ["nothing here", "late fee"])[0] == 0
    assert local_bm25("late fee", ["nothing here", "late fee"])[1] > 0


def test_llm_reranker_uses_scores_and_falls_back(container):
    items = [sc("a", text="weather and wind"), sc("b", text="late fee is two percent")]
    out, _ = LLMReranker(container).rerank("late fee", items)
    assert out[0].chunk.id == "b" and container.llm.models[0].calls[-1] == "rerank"

    class Bad:
        name = "bad"

        def complete(self, *a, **k):
            from docthread.providers.llm import LLMResult

            return LLMResult('{"scores": [0.5]}')  # wrong length

    container.llm = Bad()
    out2, _ = LLMReranker(container).rerank("late fee", items)
    assert out2[0].chunk.id == "b"  # lexical fallback


def test_cross_encoder_reranker_with_stub(monkeypatch):
    mod = types.ModuleType("sentence_transformers")

    class CrossEncoder:
        def __init__(self, name):
            self.name = name

        def predict(self, pairs):
            return [5.0 if "fee" in text else -5.0 for _, text in pairs]

    mod.CrossEncoder = CrossEncoder
    monkeypatch.setitem(sys.modules, "sentence_transformers", mod)
    out, _ = CrossEncoderReranker().rerank("q", [sc("a", text="wind"), sc("b", text="late fee")])
    assert out[0].chunk.id == "b" and out[0].score > 0.99 and out[1].score < 0.01


def test_build_reranker(container):
    assert build_reranker(container, "none").name == "none"
    assert build_reranker(container, "llm").name == "llm"
    assert build_reranker(container).name == "lexical"


def test_retriever_is_lazy_container_component(container):
    assert isinstance(container.retriever, HybridRetriever)
    assert container.retriever.reranker("none") is container.retriever.reranker("none")


def test_search_filter_rechecked(container, principal):
    """Even if a store returned a foreign chunk, the retriever drops it (defence in depth)."""
    foreign = ScoredChunk(chunk=Chunk(id="zz", text="late fee", source="x", tenant_id="t9"), score=1.0)

    class LeakyStore:
        def search(self, vector, k, flt):
            return [foreign]

    container.store = LeakyStore()
    r = container.retriever.search_one("late fee", SearchFilter(tenant_id="t1", groups=["public"]))
    assert all(x.chunk.tenant_id == "t1" for x in r)
