from __future__ import annotations

import re

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from docthread.core.models import Document
from docthread.core.text import count_tokens
from docthread.ingestion.chunking import build_chunker, contextual_text, markdown_sections, sentence_spans
from docthread.providers.embeddings import HashEmbedder

LONG = "\n\n".join(
    f"Paragraph {i}. " + " ".join(f"word{i}_{j}" for j in range(40)) + ". It ends here." for i in range(8)
)


@pytest.mark.parametrize("strategy", ["fixed", "recursive", "markdown"])
def test_chunks_respect_size_and_are_exact_slices(strategy: str) -> None:
    doc = Document(text=LONG, source="x.md")
    chunks = build_chunker(strategy, 50, 10).split(doc)
    assert len(chunks) > 3
    for ch in chunks:
        assert count_tokens(ch.text) <= 50
        assert LONG[ch.start : ch.end] == ch.text
    starts = [ch.start for ch in chunks]
    assert starts == sorted(starts)


def test_overlap_repeats_text_between_neighbours() -> None:
    chunks = build_chunker("fixed", 40, 15).split(Document(text=LONG, source="x"))
    assert any(b.start < a.end for a, b in zip(chunks, chunks[1:], strict=False))
    no_overlap = build_chunker("fixed", 40, 0).split(Document(text=LONG, source="x"))
    assert all(b.start >= a.end for a, b in zip(no_overlap, no_overlap[1:], strict=False))


def test_recursive_prefers_paragraph_boundaries() -> None:
    text = "First paragraph is short.\n\nSecond paragraph is short too."
    chunks = build_chunker("recursive", 8, 0).split(Document(text=text, source="x"))
    assert [c.text for c in chunks] == ["First paragraph is short.", "Second paragraph is short too."]


def test_huge_single_word_is_cut() -> None:
    word = "x" * 1000
    chunks = build_chunker("recursive", 20, 0).split(Document(text=word, source="x"))
    assert "".join(c.text for c in chunks) == word
    assert all(count_tokens(c.text) <= 20 for c in chunks)


def test_markdown_keeps_heading_path_and_ignores_code_fences() -> None:
    text = (
        "Intro line.\n# Billing\nBills monthly.\n## Late fees\nCapped at 25.\n```\n# not a heading\n```\n"
        "# Outages\nSEV1 is big.\n"
    )
    sections = [s for _, _, s in markdown_sections(text)]
    assert sections == ["", "Billing", "Billing > Late fees", "Outages"]
    chunks = build_chunker("markdown", 200, 0).split(Document(text=text, source="x.md"))
    late = next(c for c in chunks if "Capped" in c.text)
    assert late.metadata["section"] == "Billing > Late fees" and "# not a heading" in late.text
    assert "section" not in chunks[0].metadata


def test_semantic_breaks_between_topics() -> None:
    billing = " ".join(f"Billing invoices payment due fee number {i}." for i in range(4))
    outage = " ".join(f"Outage crews restore power grid number {i}." for i in range(4))
    text = billing + " " + outage
    calls: list[int] = []
    emb = HashEmbedder(256)

    def embed(texts: list[str]) -> list[list[float]]:
        calls.append(len(texts))
        return emb.embed(texts)

    chunks = build_chunker("semantic", 400, 0, embed=embed, breakpoint_percentile=10).split(
        Document(text=text, source="x")
    )
    assert calls == [8]
    assert any("Billing" in c.text and "Outage" not in c.text for c in chunks)
    assert all(text[c.start : c.end] == c.text for c in chunks)


def test_semantic_needs_embedder_and_unknown_strategy_fails() -> None:
    with pytest.raises(ValueError):
        build_chunker("semantic")
    with pytest.raises(ValueError):
        build_chunker("magic")


def test_sentence_spans() -> None:
    text = "One. Two is here! Three?\n\nFour."
    assert [text[s:e].strip() for s, e in sentence_spans(text)] == ["One.", "Two is here!", "Three?", "Four."]


def test_contextual_text() -> None:
    assert (
        contextual_text("body", "a.md", "Billing", 2) == "Source: a.md | Page: 2 | Section: Billing\n\nbody"
    )
    assert contextual_text("body", "a.md") == "Source: a.md\n\nbody"


_word = st.text(alphabet="abcdefghij.!?#", min_size=1, max_size=12)
_text = st.lists(
    st.tuples(_word, st.sampled_from([" ", "\n", "\n\n", "  ", ". "])), min_size=1, max_size=120
).map(lambda parts: "".join(w + sep for w, sep in parts))


@settings(max_examples=120, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    text=_text,
    size=st.integers(min_value=8, max_value=60),
    overlap=st.integers(min_value=0, max_value=20),
    strategy=st.sampled_from(["fixed", "recursive", "markdown"]),
)
def test_chunks_cover_the_whole_text(text: str, size: int, overlap: int, strategy: str) -> None:
    chunks = build_chunker(strategy, size, overlap).split(Document(text=text, source="p"))
    covered = [False] * len(text)
    for ch in chunks:
        assert text[ch.start : ch.end] == ch.text
        for i in range(ch.start, ch.end):
            covered[i] = True
    for m in re.finditer(r"\S", text):
        assert covered[m.start()], f"character {m.start()} not in any chunk"
