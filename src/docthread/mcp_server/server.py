"""DocThread as an MCP server: AI assistants (Claude Desktop, IDEs, agents) search and ask your documents.

Read-only by design: tools search, ask, list_documents, get_source and the resource docthread://documents.
No tool writes or deletes anything. Every call is authenticated and goes through the same tenant filter,
guardrails, budgets and rate limits as the REST API.

- stdio (local):  DOCTHREAD_MCP_API_KEY=sk_live_... docthread mcp
- HTTP (remote):  docthread mcp --http --port 8765   (each request needs Authorization: Bearer <key>)
- inside the API: DOCTHREAD_MCP_HTTP_ENABLED=true  -> served at /mcp by `docthread serve`
"""

import json
import logging
import os
from collections.abc import Mapping
from typing import Any

import anyio

from docthread.core.errors import DocThreadError, NotFound, Unauthorized
from docthread.core.models import Principal

log = logging.getLogger("docthread.mcp")
INSTRUCTIONS = (
    "DocThread searches the caller's company documents. Use `search` to find passages, `ask` for a "
    "cited answer, `list_documents` to see what is indexed and `get_source` to read one chunk. "
    "Cite sources by their label."
)
MAX_TOP_K = 20


class DocThreadTools:
    """The tool logic as plain methods, so the API, tests and the MCP wrapper share one implementation."""

    def __init__(self, c: Any, default_principal: Principal | None = None) -> None:
        self.c = c
        self.default_principal = default_principal

    # ---- auth
    def principal_for(self, headers: Mapping[str, str] | None) -> Principal:
        """HTTP: authenticate the headers on this request. stdio: the principal built at start-up."""
        if not getattr(self.c.settings, "auth_enabled", True):
            return self.c.auth.dev_principal()
        if headers is not None and (headers.get("authorization") or headers.get("x-api-key")):
            return self.c.auth.authenticate(headers.get("authorization"), headers.get("x-api-key"))
        if self.default_principal is not None:
            return self.default_principal
        raise Unauthorized("MCP call without credentials: set DOCTHREAD_MCP_API_KEY or send a Bearer key")

    def _allow(self, principal: Principal, permission: str) -> None:
        from docthread.api.deps import apply_rate_limit, check_permission

        check_permission(principal, permission)
        apply_rate_limit(self.c, principal)

    # ---- tools
    def search(
        self, principal: Principal, query: str, top_k: int = 5, sources: list[str] | None = None
    ) -> dict[str, Any]:
        from docthread.api.routers.search import run_search

        self._allow(principal, "search:read")
        top_k = max(1, min(int(top_k), MAX_TOP_K))
        res = run_search(self.c, principal, query, top_k, None, {"sources": sources} if sources else None)
        return {
            "results": [
                {
                    "chunk_id": h.chunk_id,
                    "source": h.source,
                    "label": h.label,
                    "text": h.text,
                    "score": h.score,
                }
                for h in res.results
            ],
            "queries": res.queries,
        }

    def ask(self, principal: Principal, question: str, session_id: str | None = None) -> dict[str, Any]:
        self._allow(principal, "chat:ask")
        answer = self.c.pipeline.ask(question, principal, session_id=session_id)
        return {
            "answer": answer.answer,
            "citations": [c.model_dump() for c in answer.citations],
            "confidence": answer.confidence,
            "refused": answer.refused,
            "grounded": answer.grounded,
            "session_id": answer.session_id,
            "request_id": answer.request_id,
        }

    def list_documents(self, principal: Principal) -> list[dict[str, Any]]:
        self._allow(principal, "documents:read")
        flt = self.c.search_filter(principal)
        groups = None if "*" in flt.groups else flt.groups
        return list(self.c.store.list_sources(principal.tenant_id, groups))

    def get_source(self, principal: Principal, chunk_id: str) -> dict[str, Any]:
        self._allow(principal, "documents:read")
        flt = self.c.search_filter(principal)
        chunks = [ch for ch in self.c.store.get([chunk_id], principal.tenant_id) if flt.matches(ch)]
        if not chunks:
            raise NotFound(f"Chunk {chunk_id!r} not found")  # same answer for "other tenant" and "missing"
        ch = chunks[0]
        return {
            "chunk_id": ch.id,
            "source": ch.source,
            "label": ch.citation_label,
            "text": ch.text,
            "metadata": {k: v for k, v in ch.metadata.items() if k != "tenant_id"},
        }


def build_server(c: Any, default_principal: Principal | None = None) -> Any:
    """Create the MCPServer (mcp>=2) or FastMCP (mcp 1.x) with DocThread's read-only tools."""
    server_cls, ctx_type, tool_error = _sdk()
    tools = DocThreadTools(c, default_principal)
    mcp = server_cls(name="docthread", instructions=INSTRUCTIONS)

    async def call(ctx: Any, fn: Any, *args: Any) -> Any:
        headers = _headers(ctx)
        try:
            principal = await anyio.to_thread.run_sync(tools.principal_for, headers)
            return await anyio.to_thread.run_sync(fn, principal, *args)
        except DocThreadError as exc:
            raise tool_error(f"{exc.code}: {exc.message}") from None

    async def search(
        query: str, top_k: int = 5, sources: list[str] | None = None, ctx: ctx_type = None
    ) -> dict:
        """Hybrid (keyword + vector) search over the documents you may see. Returns ranked passages."""
        return await call(ctx, tools.search, query, top_k, sources)

    async def ask(question: str, session_id: str | None = None, ctx: ctx_type = None) -> dict:
        """Ask a question and get a grounded answer with citations (or a refusal when unsupported)."""
        return await call(ctx, tools.ask, question, session_id)

    async def list_documents(ctx: ctx_type = None) -> dict:
        """List indexed sources you may see, with chunk counts and groups."""
        docs = await call(ctx, tools.list_documents)
        return {"documents": docs, "count": len(docs)}

    async def get_source(chunk_id: str, ctx: ctx_type = None) -> dict:
        """Read one chunk (passage) by its chunk_id, e.g. from a search result or citation."""
        return await call(ctx, tools.get_source, chunk_id)

    async def documents(ctx: ctx_type = None) -> str:
        """Indexed documents as JSON."""
        return json.dumps(await call(ctx, tools.list_documents), default=str)

    for fn in (search, ask, list_documents, get_source):
        mcp.tool(annotations=_read_only())(fn)
    mcp.resource("docthread://documents{?view}", name="documents", mime_type="application/json")(
        _with_view(documents)
    )
    mcp.docthread_tools = tools  # type: ignore[attr-defined]
    return mcp


def _with_view(fn: Any) -> Any:
    ctx_type = _sdk()[1]

    async def documents(view: str = "list", ctx: ctx_type = None) -> str:
        """Indexed documents you may see, as JSON."""
        return await fn(ctx)

    return documents


def _read_only() -> Any:
    try:
        from mcp.types import ToolAnnotations
    except ImportError:  # pragma: no cover
        return None
    return ToolAnnotations.model_validate(
        {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}
    )


def _sdk() -> tuple[Any, Any, Any]:
    try:
        from mcp.server.mcpserver import Context, MCPServer
        from mcp.server.mcpserver.exceptions import ToolError

        return MCPServer, Context, ToolError
    except ImportError:  # mcp 1.x
        from mcp.server.fastmcp import Context, FastMCP
        from mcp.server.fastmcp.exceptions import ToolError

        return FastMCP, Context, ToolError


def _headers(ctx: Any) -> Mapping[str, str] | None:
    if ctx is None:
        return None
    try:
        headers = getattr(ctx, "headers", None)
        if headers is None:
            request = getattr(ctx.request_context, "request", None)
            headers = getattr(request, "headers", None)
    except (AttributeError, LookupError, ValueError):
        return None
    if headers is None:
        return None
    return {k.lower(): v for k, v in dict(headers).items()}


def stdio_principal(c: Any) -> Principal:
    """Resolve DOCTHREAD_MCP_API_KEY once at start-up (stdio has no per-request headers)."""
    if not getattr(c.settings, "auth_enabled", True):
        return c.auth.dev_principal()
    key = os.environ.get("DOCTHREAD_MCP_API_KEY", "").strip()
    if not key:
        raise Unauthorized("Set DOCTHREAD_MCP_API_KEY to an API key for the stdio MCP server")
    return c.auth.authenticate(None, key)


class BearerGate:
    """ASGI wrapper: refuse MCP HTTP requests without a valid key before the MCP session sees them."""

    def __init__(self, app: Any, c: Any) -> None:
        self.app = app
        self.c = c

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http" and getattr(self.c.settings, "auth_enabled", True):
            headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
            try:
                principal = await anyio.to_thread.run_sync(
                    self.c.auth.authenticate, headers.get("authorization"), headers.get("x-api-key")
                )
            except DocThreadError as exc:
                await _deny(send, exc)
                return
            scope.setdefault("state", {})["principal"] = principal
        await self.app(scope, receive, send)


async def _deny(send: Any, exc: DocThreadError) -> None:
    status = exc.status_code if exc.status_code in (401, 403, 429) else 401
    body = json.dumps({"error": {"code": exc.code, "message": exc.message, "details": {}, "request_id": ""}})
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"www-authenticate", b'Bearer realm="docthread"'),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body.encode()})


def build_http_app(c: Any, path: str = "/mcp", host: str = "0.0.0.0") -> tuple[Any, Any]:  # noqa: S104  # nosec B104
    """Streamable-HTTP ASGI app guarded by BearerGate. Returns (asgi_app, server)."""
    server = build_server(c)
    kwargs: dict[str, Any] = {"streamable_http_path": path, "stateless_http": True, "json_response": True}
    try:
        app = server.streamable_http_app(host=host, **kwargs)
    except TypeError:  # mcp 1.x has no host argument
        app = server.streamable_http_app()
    return BearerGate(app, c), server


def run_stdio(c: Any) -> None:
    server = build_server(c, stdio_principal(c))
    server.run("stdio")


def run_http(c: Any, host: str = "127.0.0.1", port: int = 8765) -> None:
    import uvicorn

    app, _ = build_http_app(c, path="/mcp", host=host)
    log.info("docthread mcp listening on http://%s:%s/mcp", host, port)
    uvicorn.run(app, host=host, port=port, log_config=None)
