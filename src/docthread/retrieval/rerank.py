"""Rerankers (course branch 04): re-score the fused candidates against the original question.

- none:          keep the fusion order.
- lexical:       offline. Blend of term overlap and BM25 computed over the candidate set only,
                 normalised to 0..1.
- llm:           ask the model to score each passage (prompt rerank@v1); falls back to lexical on any failure.
- cross-encoder: a sentence-transformers CrossEncoder (lazy import, optional `local-models` extra).
"""

from __future__ import annotations

import math
from collections import Counter
from typing import Any, Protocol

from docthread.core.models import ScoredChunk, Usage
from docthread.core.text import overlap_ratio, terms
from docthread.retrieval.llmcall import call_json

RERANKERS = ("none", "lexical", "llm", "cross-encoder")


class Reranker(Protocol):
    name: str

    def rerank(self, query: str, chunks: list[ScoredChunk]) -> tuple[list[ScoredChunk], Usage]: ...


def _reorder(chunks: list[ScoredChunk], scores: list[float]) -> list[ScoredChunk]:
    pairs = sorted(zip(chunks, scores, strict=True), key=lambda p: -p[1])
    return [sc.model_copy(update={"score": round(s, 6), "rank": i + 1}) for i, (sc, s) in enumerate(pairs)]


class NoReranker:
    name = "none"

    def rerank(self, query: str, chunks: list[ScoredChunk]) -> tuple[list[ScoredChunk], Usage]:
        return [sc.model_copy(update={"rank": i + 1}) for i, sc in enumerate(chunks)], Usage()


def local_bm25(query: str, texts: list[str], k1: float = 1.5, b: float = 0.75) -> list[float]:
    """BM25 over just these texts; returns raw scores (not normalised)."""
    docs = [Counter(terms(t)) for t in texts]
    n = len(docs) or 1
    avg = (sum(sum(d.values()) for d in docs) / n) or 1.0
    df = Counter(t for d in docs for t in d)
    out = []
    for d in docs:
        dl = sum(d.values())
        s = 0.0
        for t in set(terms(query)):
            f = d.get(t, 0)
            if not f:
                continue
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            s += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * dl / avg))
        out.append(s)
    return out


class LexicalReranker:
    """score = 0.55 * term overlap + 0.35 * BM25 / max(BM25) + 0.10 * fused-score / max(fused-score)."""

    name = "lexical"

    def __init__(self, w_overlap: float = 0.55, w_bm25: float = 0.35, w_prior: float = 0.10) -> None:
        self.w = (w_overlap, w_bm25, w_prior)

    def scores(self, query: str, chunks: list[ScoredChunk]) -> list[float]:
        texts = [f"{sc.chunk.text} {sc.chunk.source}" for sc in chunks]
        bm = local_bm25(query, texts)
        bm_max = max(bm, default=0.0) or 1.0
        prior_max = max((sc.score for sc in chunks), default=0.0) or 1.0
        wo, wb, wp = self.w
        return [
            wo * overlap_ratio(query, t) + wb * (b / bm_max) + wp * max(0.0, sc.score / prior_max)
            for t, b, sc in zip(texts, bm, chunks, strict=True)
        ]

    def rerank(self, query: str, chunks: list[ScoredChunk]) -> tuple[list[ScoredChunk], Usage]:
        if not chunks:
            return [], Usage()
        return _reorder(chunks, self.scores(query, chunks)), Usage()


class LLMReranker:
    name = "llm"

    def __init__(self, c: Any, max_chars: int = 700) -> None:
        self.c = c
        self.max_chars = max_chars
        self.fallback = LexicalReranker()

    def rerank(self, query: str, chunks: list[ScoredChunk]) -> tuple[list[ScoredChunk], Usage]:
        if not chunks:
            return [], Usage()
        texts = [sc.chunk.text[: self.max_chars] for sc in chunks]
        passages = "\n".join(f"{i + 1}. {t}" for i, t in enumerate(texts))
        data, usage = call_json(
            self.c, "rerank@v1", "rerank", {"question": query, "texts": texts}, passages=passages
        )
        raw = (data or {}).get("scores")
        try:
            scores = [min(1.0, max(0.0, float(s))) for s in raw] if isinstance(raw, list) else []
        except (TypeError, ValueError):
            scores = []
        if len(scores) != len(chunks):
            ranked, _ = self.fallback.rerank(query, chunks)
            return ranked, usage
        return _reorder(chunks, scores), usage


class CrossEncoderReranker:
    name = "cross-encoder"

    def __init__(self, model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2") -> None:
        from sentence_transformers import (
            CrossEncoder,
        )  # optional extra: pip install 'docthread[local-models]'

        self._model = CrossEncoder(model)

    def rerank(self, query: str, chunks: list[ScoredChunk]) -> tuple[list[ScoredChunk], Usage]:
        if not chunks:
            return [], Usage()
        logits = self._model.predict([(query, sc.chunk.text) for sc in chunks])
        scores = [1.0 / (1.0 + math.exp(-float(x))) for x in logits]  # sigmoid -> 0..1
        return _reorder(chunks, scores), Usage()


def build_reranker(c: Any, name: str | None = None) -> Reranker:
    name = name or getattr(c.settings, "reranker", "lexical")
    if name == "none":
        return NoReranker()
    if name == "llm":
        return LLMReranker(c)
    if name == "cross-encoder":
        model = getattr(c.settings, "cross_encoder_model", "cross-encoder/ms-marco-MiniLM-L-6-v2")
        return CrossEncoderReranker(model)
    return LexicalReranker()
