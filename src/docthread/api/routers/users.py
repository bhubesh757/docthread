"""Users in the caller's tenant (users:manage). AuthService enforces "no granting more than you hold"."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Response

from docthread.api.deps import get_container, require_permission, to_dict
from docthread.api.schemas import ERRORS, UserCreate, UserOut, UserUpdate
from docthread.core.models import Principal

router = APIRouter(prefix="/v1/users", tags=["users"], responses=ERRORS)
manage = require_permission("users:manage")


@router.get("", response_model=list[UserOut], summary="List users")
def list_users(principal: Principal = Depends(manage), c: Any = Depends(get_container)) -> list[Any]:
    return to_dict(c.auth.list_users(principal))


@router.post("", response_model=UserOut, status_code=201, summary="Create a user")
def create_user(
    body: UserCreate, principal: Principal = Depends(manage), c: Any = Depends(get_container)
) -> dict[str, Any]:
    return to_dict(c.auth.create_user(principal, email=body.email, role=body.role, groups=body.groups))


@router.patch("/{user_id}", response_model=UserOut, summary="Change role, groups or disable")
def update_user(
    user_id: str, body: UserUpdate, principal: Principal = Depends(manage), c: Any = Depends(get_container)
) -> dict[str, Any]:
    return to_dict(c.auth.update_user(principal, user_id, **body.model_dump(exclude_none=True)))


@router.delete("/{user_id}", status_code=204, summary="Disable a user (soft delete)", response_class=Response)
def delete_user(
    user_id: str, principal: Principal = Depends(manage), c: Any = Depends(get_container)
) -> Response:
    c.auth.disable_user(principal, user_id)
    return Response(status_code=204)
