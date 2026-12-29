"""Pure-ASGI middlewares (they keep streaming responses and context vars working, unlike BaseHTTPMiddleware).

Order, outermost first: RequestContext (request id, access log, metrics, security headers) -> BodyLimit.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

from docthread.observability.context import new_request_id, request_id_var, tenant_var, user_var
from docthread.observability.metrics import HTTP_LATENCY, HTTP_REQUESTS

access_log = logging.getLogger("docthread.access")
_RID = re.compile(r"^[A-Za-z0-9._\-]{1,64}$")

API_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
DOCS_CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data: https:; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'"
)
WEB_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "font-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; "
    "base-uri 'self'; form-action 'self'"
)
_QUIET = ("/healthz", "/readyz", "/metrics")

Scope = dict[str, Any]


def route_template(scope: Scope) -> str:
    """Route path template (/v1/sessions/{session_id}), never the raw path, to keep metric labels bounded."""
    route = scope.get("route")
    path = getattr(route, "path", None)
    if path:
        return str(path)
    raw = str(scope.get("path", ""))
    for prefix in ("/app", "/mcp", "/docs", "/redoc"):
        if raw == prefix or raw.startswith(prefix + "/"):
            return prefix
    return "unmatched"


def csp_for(path: str) -> str:
    if path.startswith("/app") or path == "/":
        return WEB_CSP
    if path.startswith(("/docs", "/redoc")):
        return DOCS_CSP
    return API_CSP


class RequestContextMiddleware:
    """Request id in/out, security headers, structured access log and Prometheus HTTP metrics."""

    def __init__(self, app: Any, hsts: bool = True) -> None:
        self.app = app
        self.hsts = hsts

    async def __call__(self, scope: Scope, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = _header(scope, b"x-request-id")
        rid = incoming if incoming and _RID.match(incoming) else new_request_id()
        tokens = (request_id_var.set(rid), tenant_var.set(""), user_var.set(""))
        start = time.perf_counter()
        status = {"code": 500}
        started = {"yes": False}
        path = scope.get("path", "")

        async def send_wrapper(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                started["yes"] = True
                status["code"] = message["status"]
                headers = list(message.get("headers", []))
                names = {k.lower() for k, _ in headers}
                for k, v in self._security_headers(rid, path):
                    if k not in names:
                        headers.append((k, v))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:  # noqa: BLE001 - last line of defence: log it, answer 500, never leak a trace
            access_log.exception("unhandled error")
            if not started["yes"]:
                status["code"] = 500
                await _send_json(send_wrapper, 500, "internal_error", "Internal server error", {})
        finally:
            self._observe(scope, status["code"], time.perf_counter() - start, rid)
            for var, tok in zip((request_id_var, tenant_var, user_var), tokens, strict=True):
                var.reset(tok)

    def _security_headers(self, rid: str, path: str) -> list[tuple[bytes, bytes]]:
        out = [
            (b"x-request-id", rid.encode()),
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"referrer-policy", b"no-referrer"),
            (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
            (b"content-security-policy", csp_for(path).encode()),
        ]
        if self.hsts:
            out.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
        return out

    def _observe(self, scope: Scope, status: int, elapsed: float, rid: str) -> None:
        route = route_template(scope)
        method = scope.get("method", "")
        HTTP_REQUESTS.labels(method, route, str(status)).inc()
        HTTP_LATENCY.labels(route).observe(elapsed)
        if route in _QUIET and status < 400:
            return
        access_log.info(
            "%s %s %s",
            method,
            route,
            status,
            extra={
                "http_method": method,
                "route": route,
                "status": status,
                "duration_ms": round(elapsed * 1000, 2),
                "request_id": rid,
                "tenant_id": tenant_var.get(),
                "user_id": user_var.get(),
            },
        )


class BodyLimitMiddleware:
    """Refuses bodies above max_bytes with 413, using Content-Length and counting streamed chunks."""

    def __init__(self, app: Any, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        length = _header(scope, b"content-length")
        if length and length.isdigit() and int(length) > self.max_bytes:
            await _send_413(send, self.max_bytes)
            return
        seen = {"n": 0, "too_big": False}

        async def limited_receive() -> dict[str, Any]:
            message = await receive()
            if message["type"] == "http.request":
                seen["n"] += len(message.get("body", b""))
                if seen["n"] > self.max_bytes:
                    seen["too_big"] = True
                    raise _BodyTooLarge
            return message

        try:
            await self.app(scope, limited_receive, send)
        except _BodyTooLarge:
            await _send_413(send, self.max_bytes)


class _BodyTooLarge(Exception):
    pass


async def _send_413(send: Any, max_bytes: int) -> None:
    message = f"Request body is larger than {max_bytes // (1024 * 1024)} MB"
    await _send_json(send, 413, "payload_too_large", message, {"max_bytes": max_bytes})


async def _send_json(send: Any, status: int, code: str, message: str, details: dict[str, Any]) -> None:
    body = json.dumps(
        {"error": {"code": code, "message": message, "details": details, "request_id": request_id_var.get()}}
    )
    await send(
        {"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json")]}
    )
    await send({"type": "http.response.body", "body": body.encode()})


def _header(scope: Scope, name: bytes) -> str:
    for k, v in scope.get("headers", []):
        if k.lower() == name:
            return v.decode("latin-1")
    return ""
