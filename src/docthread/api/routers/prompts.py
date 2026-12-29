"""Read-only view of the versioned prompt registry."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from docthread.api.deps import get_container, get_principal
from docthread.api.schemas import ERRORS
from docthread.core.models import Principal

router = APIRouter(prefix="/v1", tags=["prompts"], responses=ERRORS)


@router.get("/prompts", response_model=list[dict[str, Any]], summary="Prompt templates and versions")
def prompts(_: Principal = Depends(get_principal), c: Any = Depends(get_container)) -> list[dict[str, Any]]:
    return c.prompts.list()
