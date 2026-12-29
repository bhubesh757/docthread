"""API keys. The plaintext key is returned once at creation; only its hash is stored.

Anyone may list and create their own keys (capped at their own role and groups); keys:manage sees and
revokes every key in the tenant. AuthService enforces both rules and writes the audit log.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Response

from docthread.api.deps import authenticated, get_container, to_dict
from docthread.api.schemas import ERRORS, ApiKeyCreate, ApiKeyCreated, ApiKeyOut
from docthread.core.models import Principal

router = APIRouter(prefix="/v1/api-keys", tags=["api-keys"], responses=ERRORS)
_SECRET_FIELDS = ("key_hash", "hash")


def _public(rec: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in rec.items() if k not in _SECRET_FIELDS}


@router.get("", response_model=list[ApiKeyOut], summary="List API keys (never the secret)")
def list_keys(principal: Principal = Depends(authenticated), c: Any = Depends(get_container)) -> list[Any]:
    return [_public(r) for r in to_dict(c.auth.list_api_keys(principal))]


@router.post("", response_model=ApiKeyCreated, status_code=201, summary="Create an API key (shown once)")
def create_key(
    body: ApiKeyCreate, principal: Principal = Depends(authenticated), c: Any = Depends(get_container)
) -> dict[str, Any]:
    record, plaintext = c.auth.create_api_key(
        principal, name=body.name, role=body.role, groups=body.groups, expires_in_days=body.expires_in_days
    )
    rec = _public(to_dict(record))
    return {
        **rec,
        "name": rec.get("name", body.name),
        "prefix": rec.get("prefix", plaintext[:12]),
        "key": plaintext,
    }


@router.delete("/{key_id}", status_code=204, summary="Revoke an API key", response_class=Response)
def revoke_key(
    key_id: str, principal: Principal = Depends(authenticated), c: Any = Depends(get_container)
) -> Response:
    c.auth.revoke_api_key(principal, key_id)
    return Response(status_code=204)
