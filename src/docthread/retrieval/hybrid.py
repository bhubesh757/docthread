"""Hybrid retrieval (course branch 04): vector + BM25, fused with weighted Reciprocal Rank Fusion,
then reranked.

    query -> transform -> [vector top-N, BM25 top-N] per query -> weighted RRF -> combine queries
          -> rerank against the original question -> top-k -> optional parent-document expansion

The tenant/group filter (`SearchFilter`) is applied inside both searches and checked again here
(defence in depth), so a chunk from another tenant or a hidden group can never come back.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from docthread.core.models import Chunk, ScoredChunk, SearchFilter, Timer, Usage
from docthread.observability.metrics import STAGE_LATENCY, TOP_SCORE
from docthread.retrieval.rerank import Reranker, build_reranker
from docthread.retrieval.transforms import QueryPlan, QueryTransformer


@dataclass
class RetrievalResult:
    chunks: list[ScoredChunk]
    queries: list[str]
    trace: list[dict[str, Any]] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)


def rrf_merge(ranked: list[tuple[list[ScoredChunk], float]], rrf_k: int = 60) -> list[ScoredChunk]:
    """Weighted Reciprocal Rank Fusion.

    score(d) = sum over lists L of  weight_L / (rrf_k + rank_L(d)),  rank starting at 1.
    Only ranks matter, so a cosine (0..1) and a BM25 score (0..30) combine fairly.
    """
    scores: dict[str, float] = {}
    best: dict[str, ScoredChunk] = {}
    found_by: dict[str, set[str]] = {}
    for results, weight in ranked:
        for pos, sc in enumerate(results, start=1):
            cid = sc.chunk.id
            scores[cid] = scores.get(cid, 0.0) + weight / (rrf_k + pos)
            best.setdefault(cid, sc)
            found_by.setdefault(cid, set()).add(sc.retriever)
    order = sorted(scores, key=lambda cid: (-scores[cid], cid))
    return [
        ScoredChunk(
            chunk=best[cid].chunk,
            score=round(scores[cid], 6),
            retriever="+".join(sorted(found_by[cid])),
            rank=i + 1,
        )
        for i, cid in enumerate(order)
    ]


def union(lists: list[list[ScoredChunk]]) -> list[ScoredChunk]:
    """Multi-query: keep each chunk once with its best fused score."""
    best: dict[str, ScoredChunk] = {}
    for results in lists:
        for sc in results:
            if sc.chunk.id not in best or sc.score > best[sc.chunk.id].score:
                best[sc.chunk.id] = sc
    return sorted(best.values(), key=lambda sc: (-sc.score, sc.chunk.id))


def interleave(lists: list[list[ScoredChunk]]) -> list[ScoredChunk]:
    """Decompose: round-robin over sub-question results so every sub-question gets a seat."""
    out: list[ScoredChunk] = []
    seen: set[str] = set()
    for i in range(max((len(x) for x in lists), default=0)):
        for results in lists:
            if i < len(results) and results[i].chunk.id not in seen:
                seen.add(results[i].chunk.id)
                out.append(results[i])
    return out


class HybridRetriever:
    def __init__(self, c: Any) -> None:
        self.c = c
        self.transformer = QueryTransformer(c)
        self._rerankers: dict[str, Reranker] = {}

    def _setting(self, name: str, default: Any) -> Any:
        return getattr(self.c.settings, name, default)

    def reranker(self, name: str | None = None) -> Reranker:
        key = name or self._setting("reranker", "lexical")
        if key not in self._rerankers:
            self._rerankers[key] = build_reranker(self.c, key)
        return self._rerankers[key]

    # ------------------------------------------------------------------ one query
    def search_one(
        self,
        query: str,
        flt: SearchFilter,
        embed_text: str | None = None,
        trace: list[dict[str, Any]] | None = None,
    ) -> list[ScoredChunk]:
        n = int(self._setting("candidate_k", 20))
        t = Timer()
        vector = self.c.embedder.embed([embed_text or query])[0]
        vec = [sc for sc in self.c.store.search(vector, n, flt) if flt.matches(sc.chunk)]
        STAGE_LATENCY.labels("vector").observe(t.ms / 1000)
        t2 = Timer()
        kw = [sc for sc in self.c.bm25.search(query, n, flt) if flt.matches(sc.chunk)]
        STAGE_LATENCY.labels("bm25").observe(t2.ms / 1000)
        fused = rrf_merge(
            [
                (vec, float(self._setting("vector_weight", 1.0))),
                (kw, float(self._setting("bm25_weight", 1.0))),
            ],
            int(self._setting("rrf_k", 60)),
        )
        if trace is not None:
            trace.append(
                {
                    "step": "search",
                    "query": query,
                    "vector": len(vec),
                    "bm25": len(kw),
                    "fused": len(fused),
                    "ms": t.ms,
                }
            )
        return fused

    # ------------------------------------------------------------------ full retrieval
    def retrieve(
        self,
        query: str,
        flt: SearchFilter,
        k: int | None = None,
        transform: str | None = None,
        history: list[dict[str, str]] | str | None = None,
        reranker: str | None = None,
        expand: bool | None = None,
    ) -> RetrievalResult:
        k = int(k or self._setting("top_k", 5))
        trace: list[dict[str, Any]] = []
        t = Timer()
        plan: QueryPlan = self.transformer.plan(query, transform, history)
        STAGE_LATENCY.labels("transform").observe(t.ms / 1000)
        trace.append(
            {
                "step": "transform",
                "transform": plan.transform,
                "queries": plan.queries,
                "note": plan.note,
                "ms": t.ms,
            }
        )

        per_query = [
            self.search_one(q, flt, e, trace) for q, e in zip(plan.queries, plan.embed_texts, strict=True)
        ]
        candidates = (
            per_query[0]
            if len(per_query) == 1
            else (interleave(per_query) if plan.combine == "interleave" else union(per_query))
        )

        t3 = Timer()
        rr = self.reranker(reranker)
        ranked, rr_usage = rr.rerank(query, candidates)
        STAGE_LATENCY.labels("rerank").observe(t3.ms / 1000)
        top = ranked[:k]
        trace.append(
            {
                "step": "rerank",
                "reranker": rr.name,
                "candidates": len(candidates),
                "kept": len(top),
                "top_score": top[0].score if top else 0.0,
                "ms": t3.ms,
            }
        )
        if top:
            TOP_SCORE.observe(min(1.0, max(0.0, top[0].score)))

        if expand if expand is not None else bool(self._setting("parent_expansion", False)):
            t4 = Timer()
            top = self.expand_neighbours(top, flt)
            STAGE_LATENCY.labels("expand").observe(t4.ms / 1000)
            trace.append({"step": "expand", "ms": t4.ms})
        STAGE_LATENCY.labels("retrieve").observe(t.ms / 1000)
        return RetrievalResult(top, plan.queries, trace, plan.usage + rr_usage)

    # ------------------------------------------------------------------ parent-document expansion
    def expand_neighbours(
        self, chunks: list[ScoredChunk], flt: SearchFilter, window: int = 1
    ) -> list[ScoredChunk]:
        """Glue the previous and next chunk of the same source onto each hit.

        Only chunks of the same tenant and visible groups are used.
        """
        if not chunks:
            return chunks
        wanted = {sc.chunk.source for sc in chunks}
        index: dict[tuple[str, int], Chunk] = {}
        for ch in self.c.store.iter_chunks(flt.tenant_id):
            idx = ch.metadata.get("chunk_index")
            if ch.source in wanted and isinstance(idx, int) and flt.matches(ch):
                index[(ch.source, idx)] = ch
        out = []
        for sc in chunks:
            idx = sc.chunk.metadata.get("chunk_index")
            if not isinstance(idx, int):
                out.append(sc)
                continue
            parts, used = [], []
            for j in range(idx - window, idx + window + 1):
                ch = sc.chunk if j == idx else index.get((sc.chunk.source, j))
                if ch is not None:
                    parts.append(ch.text.strip())
                    used.append(ch.id)
            meta = {**sc.chunk.metadata, "expanded_with": [u for u in used if u != sc.chunk.id]}
            out.append(
                sc.model_copy(
                    update={"chunk": sc.chunk.model_copy(update={"text": "\n".join(parts), "metadata": meta})}
                )
            )
        return out
