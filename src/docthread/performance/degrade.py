"""Graceful degradation when the LLM providers are down (docs/18-reliability.md).

When every model's circuit breaker is open (or the fallback chain raises ProviderError), the ask pipeline
can still help: serve a cached answer if there is one, otherwise return a clear "service degraded"
message with the most relevant sources, instead of a 500 error.
"""

from __future__ import annotations

from typing import Any

from docthread.core.models import Answer, Citation, Principal, ScoredChunk
from docthread.observability.metrics import ANSWERS

DEGRADED_MESSAGE = (
    "The AI service is temporarily degraded, so I can't write an answer right now. "
    "These are the most relevant passages I found; please try again in a minute."
)


def llm_degraded(llm: Any) -> bool:
    """True when every model in a ResilientLLM chain has an open circuit."""
    breakers = getattr(llm, "breakers", None)
    if not breakers:
        return False
    return all(b.state == "open" for b in breakers.values())


def degraded_answer(
    c: Any, question: str, principal: Principal, chunks: list[ScoredChunk] | None = None
) -> Answer:
    """Cache-only answer if possible, else the degraded message with up to three source passages."""
    try:
        cached = c.cache.get(question, principal)
    except Exception:  # noqa: BLE001 - the cache may be down too (for example Redis)
        cached = None
    if cached is not None:
        cached.trace = [*cached.trace, {"step": "degraded", "served": "cache"}]
        ANSWERS.labels(cached.route, "degraded_cache").inc()
        return cached
    cites = [
        Citation(
            chunk_id=sc.chunk.id,
            source=sc.chunk.source,
            label=sc.chunk.citation_label,
            quote=sc.chunk.text.strip()[:240],
            score=round(sc.score, 4),
        )
        for sc in (chunks or [])[:3]
    ]
    ANSWERS.labels("documents", "degraded").inc()
    return Answer(
        answer=DEGRADED_MESSAGE,
        citations=cites,
        refused=True,
        grounded=True,
        confidence=0.0,
        trace=[{"step": "degraded", "served": "sources" if cites else "message"}],
    )
