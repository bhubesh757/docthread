"""Choose the answering model and save its API key. Owner of the default tenant only: it is server-wide."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, SecretStr

from docthread.api.deps import get_container, require_permission
from docthread.api.schemas import ERRORS
from docthread.core.errors import Forbidden
from docthread.core.models import Principal
from docthread.providers import llm_settings

router = APIRouter(prefix="/v1/admin/llm", tags=["admin"], responses=ERRORS)


class LLMKeyIn(BaseModel):
    provider: str
    api_key: SecretStr
    model: str = Field(default="", max_length=200)
    base_url: str = Field(default="", max_length=500)


def operator(principal: Principal = Depends(require_permission("tenant:manage"))) -> Principal:
    if principal.tenant_id != "default":
        raise Forbidden("only the server owner can change the model")
    return principal


def _apply(c: Any, principal: Principal, action: str, target: str) -> dict[str, Any]:
    refresh = getattr(c.llm, "refresh", None)
    if refresh:
        refresh()
    c.cache.invalidate_tenant(principal.tenant_id)  # cached answers came from the previous model
    c.auth.audit(principal, action, target)
    return llm_settings.status(c)


@router.get("")
def get_llm(c: Any = Depends(get_container), _: Principal = Depends(operator)) -> dict[str, Any]:
    return llm_settings.status(c)


@router.post("")
def save_llm(
    body: LLMKeyIn, c: Any = Depends(get_container), principal: Principal = Depends(operator)
) -> dict[str, Any]:
    llm_settings.save(c, body.provider, body.api_key.get_secret_value(), body.model, body.base_url)
    return _apply(c, principal, "llm.save", body.provider)


@router.delete("")
def clear_llm(c: Any = Depends(get_container), principal: Principal = Depends(operator)) -> dict[str, Any]:
    llm_settings.clear(c)
    return _apply(c, principal, "llm.clear", "")
