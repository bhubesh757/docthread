"""Tenants. Only the platform operator (the bootstrap owner, DOCTHREAD_BOOTSTRAP_ADMIN_KEY) may create one."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from docthread.api.deps import authenticated, get_container, to_dict
from docthread.api.schemas import ERRORS, TenantCreate, TenantCreated, TenantOut
from docthread.core.errors import Forbidden
from docthread.core.models import Principal

router = APIRouter(prefix="/v1/tenants", tags=["tenants"], responses=ERRORS)


def platform_admin(
    principal: Principal = Depends(authenticated), c: Any = Depends(get_container)
) -> Principal:
    if not c.auth.is_platform_admin(principal):
        raise Forbidden("Only the platform bootstrap key can create tenants")
    return principal


@router.post("", response_model=TenantCreated, status_code=201, summary="Create a tenant and its owner key")
def create_tenant(
    body: TenantCreate, principal: Principal = Depends(platform_admin), c: Any = Depends(get_container)
) -> dict[str, Any]:
    tenant, key = c.auth.create_tenant(body.name, body.admin_email, actor=principal)
    return {"tenant": to_dict(tenant), "owner_api_key": key}


@router.get("/current", response_model=TenantOut, summary="The caller's tenant")
def current_tenant(
    principal: Principal = Depends(authenticated), c: Any = Depends(get_container)
) -> dict[str, Any]:
    return to_dict(c.auth.get_tenant(principal.tenant_id))
