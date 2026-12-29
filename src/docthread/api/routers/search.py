"""Raw hybrid search (no generation). Always filtered by the caller's tenant and groups."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from docthread.api.deps import get_container, require_permission
from docthread.api.schemas import ERRORS, SearchHit, SearchRequest, SearchResponse
from docthread.core.errors import GuardrailBlocked
from docthread.core.models import Principal, ScoredChunk, Timer
from docthread.observability.tracing import span

router = APIRouter(prefix="/v1", tags=["search"], responses=ERRORS)


def hit(sc: ScoredChunk) -> SearchHit:
    ch = sc.chunk
    return SearchHit(
        chunk_id=ch.id,
        source=ch.source,
        label=ch.citation_label,
        text=ch.text,
        score=round(float(sc.score), 4),
        retriever=sc.retriever,
        metadata=ch.metadata,
    )


def run_search(
    c: Any,
    principal: Principal,
    query: str,
    top_k: int | None = None,
    transform: str | None = None,
    filters: dict[str, Any] | None = None,
) -> SearchResponse:
    """Shared by the API and the MCP server: input guard, tenant filter, retrieve."""
    timer = Timer()
    guard = c.guards.check_input(query, principal)
    if not guard.allowed:
        raise GuardrailBlocked("Query blocked by guardrails", details={"categories": guard.categories})
    flt = c.search_filter(principal, **(filters or {}))
    with span("docthread.search", tenant=principal.tenant_id, top_k=top_k):
        result = c.retriever.retrieve(guard.text or query, flt, k=top_k, transform=transform)
    return SearchResponse(
        results=[hit(sc) for sc in result.chunks], queries=list(result.queries), latency_ms=timer.ms
    )


@router.post("/search", response_model=SearchResponse, summary="Hybrid search over your documents")
def search(
    body: SearchRequest,
    principal: Principal = Depends(require_permission("search:read")),
    c: Any = Depends(get_container),
) -> SearchResponse:
    filters = body.filters.model_dump(exclude_none=True) if body.filters else None
    return run_search(c, principal, body.query, body.top_k, body.transform, filters)
