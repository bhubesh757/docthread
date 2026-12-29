"""FastAPI dependencies: container, principal (who is calling), permissions and rate limits."""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Callable
from typing import Any

from fastapi import Depends, Request

from docthread.core.errors import Forbidden
from docthread.core.models import Principal
from docthread.observability.context import tenant_var, user_var

log = logging.getLogger("docthread.api")


def get_container(request: Request) -> Any:
    return request.app.state.container


def get_principal(request: Request, c: Any = Depends(get_container)) -> Principal:
    """Authenticate with `Authorization: Bearer ...` or `X-API-Key`. With auth disabled, a dev principal."""
    cached = getattr(request.state, "principal", None)
    if cached is not None:
        return cached
    if not getattr(c.settings, "auth_enabled", True):
        principal = c.auth.dev_principal()
    else:
        principal = c.auth.authenticate(
            request.headers.get("authorization"), request.headers.get("x-api-key")
        )
    request.state.principal = principal
    tenant_var.set(principal.tenant_id)
    user_var.set(principal.user_id)
    return principal


def check_permission(principal: Principal, permission: str) -> None:
    """Delegate to docthread.auth.rbac.require; raise Forbidden when the role lacks the permission."""
    try:
        from docthread.auth.rbac import require
    except ImportError:  # pragma: no cover - auth package always ships with the API
        if not principal.can(permission):
            raise Forbidden(f"Missing permission {permission}") from None
        return
    require(principal, permission)


def apply_rate_limit(c: Any, principal: Principal) -> None:
    limiter = getattr(c, "rate_limiter", None)
    if limiter is not None:
        limiter.hit(f"{principal.tenant_id}:{principal.user_id}")


def require_permission(permission: str, *, rate_limit: bool = True) -> Callable[..., Principal]:
    """Dependency factory: `principal = Depends(require_permission("chat:ask"))`."""

    def dependency(
        request: Request, principal: Principal = Depends(get_principal), c: Any = Depends(get_container)
    ) -> Principal:
        check_permission(principal, permission)
        if rate_limit and not getattr(request.state, "rate_limited", False):
            request.state.rate_limited = True
            apply_rate_limit(c, principal)
        return principal

    dependency.__name__ = f"require_{permission.replace(':', '_')}"
    return dependency


def authenticated(
    request: Request, principal: Principal = Depends(get_principal), c: Any = Depends(get_container)
) -> Principal:
    """Any signed-in caller, rate limited. Use when the service layer does its own permission checks."""
    if not getattr(request.state, "rate_limited", False):
        request.state.rate_limited = True
        apply_rate_limit(c, principal)
    return principal


def to_dict(obj: Any) -> Any:
    """Turn pydantic models, dataclasses and tuples from other layers into JSON-ready values."""
    if obj is None or isinstance(obj, str | int | float | bool):
        return obj
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_dict(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, dict):
        return {k: to_dict(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple | set):
        return [to_dict(v) for v in obj]
    if hasattr(obj, "_asdict"):
        return to_dict(obj._asdict())
    return obj
