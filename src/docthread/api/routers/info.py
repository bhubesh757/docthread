"""Public build info (no auth): what is running and which features are on. No secrets."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from docthread import __version__
from docthread.api.deps import get_container
from docthread.api.schemas import InfoOut
from docthread.providers import llm_settings

router = APIRouter(prefix="/v1", tags=["info"])


def _active_llm(c: Any) -> str:
    st = llm_settings.status(c)
    return f"{st['provider']}:{st['model']}"


def build_info(c: Any) -> InfoOut:
    s = c.settings
    embed_model = s.embedding_dim if s.embedding_provider == "hash" else s.embedding_model
    return InfoOut(
        version=__version__,
        mode=s.mode,
        llm=_active_llm(c),
        embedder=f"{s.embedding_provider}:{embed_model}",
        vector_store=s.vector_store,
        oidc_login_url=s.oidc_login_url if s.oidc_issuer else None,
        grafana_url=s.grafana_url,
        features={
            "auth": s.auth_enabled,
            "oidc": bool(s.oidc_issuer),
            "guardrails": s.guardrails_enabled,
            "cache": s.cache_enabled,
            "web_search": s.web_search_enabled,
            "vision": s.vision_enabled,
            "reranker": s.reranker,
            "query_transform": s.query_transform,
            "queue": s.queue_backend,
            "mcp_http": bool(getattr(s, "mcp_http_enabled", False)),
            "tracing": bool(s.otel_endpoint),
        },
    )


@router.get("/info", response_model=InfoOut, summary="Version, mode and enabled features")
def info(c: Any = Depends(get_container)) -> InfoOut:
    return build_info(c)
