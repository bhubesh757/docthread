"""Request-scoped context (request_id, tenant, user) carried through logs, traces and the pipeline."""

from __future__ import annotations

import contextvars
import uuid

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")
tenant_var: contextvars.ContextVar[str] = contextvars.ContextVar("tenant_id", default="")
user_var: contextvars.ContextVar[str] = contextvars.ContextVar("user_id", default="")


def new_request_id() -> str:
    return "req_" + uuid.uuid4().hex[:20]


def current_request_id() -> str:
    rid = request_id_var.get()
    if not rid:
        rid = new_request_id()
        request_id_var.set(rid)
    return rid
