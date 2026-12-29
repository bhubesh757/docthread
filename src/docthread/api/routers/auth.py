"""POST /v1/auth/token (API key -> short-lived JWT) and GET /v1/auth/me."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from docthread.api.deps import get_container, get_principal
from docthread.api.schemas import ERRORS, MeResponse, TokenRequest, TokenResponse
from docthread.auth.rbac import permissions_for
from docthread.core.models import Principal

router = APIRouter(prefix="/v1/auth", tags=["auth"], responses=ERRORS)


@router.post("/token", response_model=TokenResponse, summary="Exchange an API key for a short-lived JWT")
def issue_token(body: TokenRequest, c: Any = Depends(get_container)) -> TokenResponse:
    """Browsers and the web app keep the JWT in memory instead of the long-lived key."""
    principal = c.auth.authenticate(None, body.api_key)
    issued = c.auth.issue_jwt(principal)
    if isinstance(issued, dict):
        return TokenResponse(
            access_token=issued["access_token"],
            expires_in=int(issued.get("expires_in", c.settings.jwt_ttl_s)),
        )
    if isinstance(issued, tuple):
        return TokenResponse(access_token=issued[0], expires_in=int(issued[1]))
    return TokenResponse(access_token=str(issued), expires_in=int(c.settings.jwt_ttl_s))


@router.get("/me", response_model=MeResponse, summary="Who am I, and what may I do")
def me(principal: Principal = Depends(get_principal)) -> MeResponse:
    return MeResponse(
        user_id=principal.user_id,
        tenant_id=principal.tenant_id,
        role=principal.role,
        groups=principal.groups,
        auth_method=principal.auth_method,
        permissions=permissions_for(principal.role),
    )
