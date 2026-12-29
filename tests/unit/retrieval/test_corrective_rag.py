from __future__ import annotations

from docthread_retrieval_samples import build_container, load_samples

from docthread.providers.llm import FakeLLM
from docthread.retrieval.grading import ChunkGrader, CorrectiveRAG


def test_grader_drops_irrelevant_chunks(container, principal):
    r = container.retriever.retrieve("How much is the late fee?", container.search_filter(principal))
    g = ChunkGrader(container).grade("How much is the late fee?", r.chunks)
    assert g.kept and g.dropped
    assert all("fee" in x.chunk.text.lower() for x in g.kept)


def test_crag_uses_relevant_chunks(container, principal):
    out = CorrectiveRAG(container).run("How much is the late fee?", container.search_filter(principal))
    assert out.action == "use" and out.chunks
    assert any(t["step"] == "grade" for t in out.trace)


def test_crag_rewrites_then_says_idk(container, principal):
    out = CorrectiveRAG(container).run("Who painted the Mona Lisa?", container.search_filter(principal))
    assert out.action == "idk" and out.chunks == []
    steps = [t["step"] for t in out.trace]
    assert "crag_retry" in steps and steps[-1] == "crag_idk"


def test_crag_retry_can_recover(container, principal):
    calls = {"n": 0}
    real = container.retriever.retrieve

    def flaky(query, flt, **kw):
        calls["n"] += 1
        r = real(query, flt, **kw)
        if calls["n"] == 1:
            r.chunks = [x for x in r.chunks if x.chunk.source == "error-codes.md"]  # irrelevant first try
        return r

    container.retriever.retrieve = flaky
    out = CorrectiveRAG(container).run("How much is the late fee?", container.search_filter(principal))
    assert out.action == "rewrite" and out.chunks


def test_crag_web_fallback(container, principal):
    out = CorrectiveRAG(container).run(
        "Who painted the Mona Lisa today?", container.search_filter(principal), allow_web=True
    )
    assert out.action == "web" and out.chunks
    assert all(x.chunk.metadata["origin"] == "web" and x.chunk.tenant_id == "t1" for x in out.chunks)


def test_grader_falls_back_to_overlap_when_llm_fails(tmp_path, principal):
    c = build_container(tmp_path, overrides={"llm": FakeLLM(fail_times=1000)})
    load_samples(c)
    r = c.retriever.retrieve("late fee", c.search_filter(principal), transform="none")
    g = ChunkGrader(c).grade("late fee", r.chunks)
    assert g.kept and all("fee" in x.chunk.text.lower() for x in g.kept)


def test_grading_can_be_skipped(container, principal):
    out = CorrectiveRAG(container).run(
        "Who painted the Mona Lisa?", container.search_filter(principal), grade=False
    )
    assert out.chunks and out.action == "use"
