"""Groups drive document visibility (ABAC). Listing is open to every user; creating needs groups:manage."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from docthread.api.deps import authenticated, get_container, require_permission, to_dict
from docthread.api.schemas import ERRORS, GroupCreate, GroupOut
from docthread.core.models import Principal

router = APIRouter(prefix="/v1/groups", tags=["groups"], responses=ERRORS)


@router.get("", response_model=list[GroupOut], summary="List groups")
def list_groups(principal: Principal = Depends(authenticated), c: Any = Depends(get_container)) -> list[Any]:
    return to_dict(c.auth.list_groups(principal))


@router.post("", response_model=GroupOut, status_code=201, summary="Create a group")
def create_group(
    body: GroupCreate,
    principal: Principal = Depends(require_permission("groups:manage")),
    c: Any = Depends(get_container),
) -> dict[str, Any]:
    return to_dict(c.auth.create_group(principal, body.name, body.description))
