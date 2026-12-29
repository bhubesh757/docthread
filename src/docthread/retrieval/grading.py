"""Corrective RAG (course branch 09): grade what we retrieved before we let the model answer from it.

1. Retrieve and grade each chunk (prompt grade@v1, task "grade"); drop irrelevant chunks.
2. Nothing relevant? Rewrite the query once (prompt rewrite@v1) and retry with a wider multi-query search.
3. Still nothing? Use web search if it is enabled; otherwise return no chunks, and the generator says
   "I don't know based on the documents I can see." instead of guessing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from docthread.core.models import ScoredChunk, SearchFilter, Timer, Usage
from docthread.core.text import overlap_ratio
from docthread.retrieval.hybrid import RetrievalResult
from docthread.retrieval.llmcall import call_json
from docthread.retrieval.transforms import format_history


@dataclass
class GradeResult:
    kept: list[ScoredChunk]
    dropped: list[str]
    usage: Usage = field(default_factory=Usage)


@dataclass
class CRAGResult:
    chunks: list[ScoredChunk]
    queries: list[str]
    trace: list[dict[str, Any]] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    action: str = "use"  # use | rewrite | web | idk


class ChunkGrader:
    """Asks the LLM whether each chunk helps answer the question.

    On provider failure it falls back to term overlap.
    """

    def __init__(self, c: Any, fallback_threshold: float = 0.2) -> None:
        self.c = c
        self.fallback_threshold = fallback_threshold

    def grade(self, question: str, chunks: list[ScoredChunk]) -> GradeResult:
        kept: list[ScoredChunk] = []
        dropped: list[str] = []
        usage = Usage()
        for sc in chunks:
            data, u = call_json(self.c, "grade@v1", "grade", {"question": question, "text": sc.chunk.text})
            usage = usage + u
            if data is not None:
                relevant = bool(data.get("relevant"))
            else:
                relevant = overlap_ratio(question, sc.chunk.text) >= self.fallback_threshold
            if relevant:
                kept.append(sc)
            else:
                dropped.append(sc.chunk.id)
        return GradeResult(kept, dropped, usage)


class CorrectiveRAG:
    def __init__(self, c: Any, retriever: Any | None = None) -> None:
        self.c = c
        self.retriever = retriever or c.retriever
        self.grader = ChunkGrader(c)

    def _rewrite(self, question: str, history: list[dict[str, str]] | None) -> tuple[str, Usage]:
        data, usage = call_json(
            self.c,
            "rewrite@v1",
            "rewrite",
            {"question": question, "history": history or []},
            history=format_history(history),
        )
        return str((data or {}).get("query") or question), usage

    def run(
        self,
        question: str,
        flt: SearchFilter,
        *,
        k: int | None = None,
        transform: str | None = None,
        history: list[dict[str, str]] | None = None,
        allow_web: bool = False,
        grade: bool = True,
    ) -> CRAGResult:
        t = Timer()
        first: RetrievalResult = self.retriever.retrieve(
            question, flt, k=k, transform=transform, history=history
        )
        out = CRAGResult([], list(first.queries), list(first.trace), first.usage)
        if not grade:
            out.chunks = first.chunks
            return out
        g = self.grader.grade(question, first.chunks)
        out.usage = out.usage + g.usage
        out.trace.append({"step": "grade", "kept": len(g.kept), "dropped": g.dropped, "ms": t.ms})
        if g.kept:
            out.chunks = g.kept
            return out

        new_q, u = self._rewrite(question, history)
        retry = self.retriever.retrieve(new_q, flt, k=k, transform="multi-query", history=history)
        g2 = self.grader.grade(new_q, retry.chunks)
        out.usage = out.usage + u + retry.usage + g2.usage
        out.queries += [q for q in retry.queries if q not in out.queries]
        out.trace.append({"step": "crag_retry", "query": new_q, "kept": len(g2.kept), "ms": t.ms})
        if g2.kept:
            out.chunks, out.action = g2.kept, "rewrite"
            return out

        if allow_web:
            from docthread.agents.web import web_chunks

            web = web_chunks(self.c, question, flt.tenant_id)
            out.chunks, out.action = web, "web"
            out.trace.append({"step": "crag_web", "results": len(web), "ms": t.ms})
            return out
        out.action = "idk"
        out.trace.append({"step": "crag_idk", "ms": t.ms})
        return out
