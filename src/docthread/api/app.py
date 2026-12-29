"""FastAPI app factory. `uvicorn docthread.api.app:create_app --factory` or `docthread serve`."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from starlette.routing import Route

from docthread import __version__
from docthread.api.errors import install_error_handlers
from docthread.api.middleware import BodyLimitMiddleware, RequestContextMiddleware
from docthread.api.routers import (
    admin,
    api_keys,
    auth,
    chat,
    documents,
    eval,
    feedback,
    groups,
    health,
    info,
    jobs,
    llm_settings,
    prompts,
    search,
    sessions,
    tenants,
    users,
)
from docthread.api.web import mount_web
from docthread.observability.logging import configure_logging
from docthread.observability.tracing import setup_tracing

log = logging.getLogger("docthread.api")

ROUTERS = (
    health,
    info,
    auth,
    tenants,
    users,
    groups,
    api_keys,
    documents,
    jobs,
    llm_settings,
    search,
    chat,
    sessions,
    feedback,
    eval,
    admin,
    prompts,
)

DESCRIPTION = """
DocThread answers questions from your own documents with citations, per tenant and per group.

**Auth**: send `Authorization: Bearer <JWT or API key>` or `X-API-Key: sk_live_...`.
Exchange a key for a short-lived JWT with `POST /v1/auth/token`.

**Errors** always look like `{"error": {"code", "message", "details", "request_id"}}`;
429 responses carry `Retry-After`. Every response carries `X-Request-ID`.
"""


def warm(c: Any) -> None:
    """Touch the components a request needs so the first request is not slow and failures show at boot."""
    _ = c.db, c.store
    c.auth.ensure_bootstrap()
    _ = c.feedback


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    c = app.state.container
    warm(c)
    async with AsyncExitStack() as stack:
        mcp_server = getattr(app.state, "mcp_server", None)
        if mcp_server is not None:
            await stack.enter_async_context(mcp_server.session_manager.run())
        log.info("docthread api ready", extra={"mode": c.settings.mode, "env": c.settings.env})
        yield


def create_app(container: Any = None) -> FastAPI:
    if container is None:
        from docthread.container import get_container

        container = get_container()
    settings = container.settings
    configure_logging(settings)
    app = FastAPI(
        title="DocThread API",
        version=__version__,
        description=DESCRIPTION,
        lifespan=lifespan,
        openapi_tags=[{"name": r.router.tags[0]} for r in ROUTERS if r.router.tags],
    )
    app.state.container = container
    install_error_handlers(app)
    for module in ROUTERS:
        app.include_router(module.router)
    _maybe_mount_mcp(app, container)
    mount_web(app, Path(getattr(settings, "web_dist", "web/dist")))
    _add_middleware(app, settings)
    setup_tracing(settings, app)
    return app


def _add_middleware(app: FastAPI, settings: Any) -> None:
    # Added last = outermost. Request context wraps everything so even 413s get a request id.
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "X-API-Key", "Content-Type", "X-Request-ID", "Accept"],
        expose_headers=["X-Request-ID", "Retry-After"],
    )
    app.add_middleware(BodyLimitMiddleware, max_bytes=int(settings.max_upload_mb) * 1024 * 1024 + 64 * 1024)
    app.add_middleware(RequestContextMiddleware, hsts=settings.env != "dev")


def _maybe_mount_mcp(app: FastAPI, c: Any) -> None:
    if not getattr(c.settings, "mcp_http_enabled", False):
        return
    try:
        from docthread.mcp_server.server import build_http_app
    except ImportError:
        log.warning("DOCTHREAD_MCP_HTTP_ENABLED is set but the mcp package is not installed")
        return
    asgi, server = build_http_app(c, path="/mcp")
    app.state.mcp_server = server
    # A plain route (not a mount) so POST /mcp works without a trailing-slash redirect.
    app.router.routes.append(Route("/mcp", endpoint=asgi, include_in_schema=False))
