"""Server-side chat sessions (conversation memory). A caller only ever sees their own sessions."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Response

from docthread.api.deps import get_container, require_permission, to_dict
from docthread.api.schemas import ERRORS, SessionCreate, SessionOut
from docthread.core.models import Principal

router = APIRouter(prefix="/v1/sessions", tags=["sessions"], responses=ERRORS)
own = require_permission("sessions:own")


@router.post("", response_model=SessionOut, status_code=201, summary="Start a session")
def create_session(
    body: SessionCreate | None = None, principal: Principal = Depends(own), c: Any = Depends(get_container)
) -> dict[str, Any]:
    return to_dict(c.sessions.create(principal, title=(body.title if body else None) or ""))


@router.get("", response_model=list[SessionOut], summary="Your sessions, newest first")
def list_sessions(principal: Principal = Depends(own), c: Any = Depends(get_container)) -> list[Any]:
    return to_dict(c.sessions.list(principal))


@router.get("/{session_id}", response_model=dict[str, Any], summary="A session with its messages")
def get_session(
    session_id: str, principal: Principal = Depends(own), c: Any = Depends(get_container)
) -> dict:
    return to_dict(c.sessions.get(session_id, principal, include_messages=True))


@router.delete("/{session_id}", status_code=204, summary="Delete a session", response_class=Response)
def delete_session(
    session_id: str, principal: Principal = Depends(own), c: Any = Depends(get_container)
) -> Response:
    c.sessions.delete(session_id, principal)  # raises NotFound for someone else's session
    return Response(status_code=204)
