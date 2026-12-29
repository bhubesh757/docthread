"""Thumbs up / down on an answer, linked by its request_id."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from docthread.api.deps import get_container, require_permission
from docthread.api.schemas import ERRORS, FeedbackCreate, FeedbackOut
from docthread.core.models import Principal

router = APIRouter(prefix="/v1", tags=["feedback"], responses=ERRORS)


@router.post("/feedback", response_model=FeedbackOut, status_code=201, summary="Rate an answer")
def feedback(
    body: FeedbackCreate,
    principal: Principal = Depends(require_permission("feedback:write")),
    c: Any = Depends(get_container),
) -> dict[str, Any]:
    return c.feedback.record(principal, body.request_id, body.rating, body.comment)
