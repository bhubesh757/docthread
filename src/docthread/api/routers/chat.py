"""Ask a question. JSON answer with citations, or Server-Sent Events when stream=true."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from docthread.api.deps import get_container, require_permission
from docthread.api.schemas import ERRORS, ChatRequest
from docthread.api.sse import sse_response
from docthread.core.models import Answer, Principal
from docthread.observability.tracing import span

router = APIRouter(prefix="/v1", tags=["chat"], responses=ERRORS)

_SSE_DOC = {
    "description": "Answer, or an SSE stream when `stream: true` or `Accept: text/event-stream`",
    "content": {
        "text/event-stream": {
            "example": (
                'event: meta\ndata: {"request_id": "req_...", "session_id": "sess_..."}\n\n'
                'event: route\ndata: {"route": "documents", "reason": "..."}\n\n'
                'event: retrieval\ndata: {"count": 4, "queries": ["late payment fee"]}\n\n'
                'event: token\ndata: {"text": "The late fee is "}\n\n'
                'event: sources\ndata: {"citations": [...]}\n\n'
                'event: done\ndata: {"answer": "...", "citations": [...]}\n\n'
            )
        }
    },
}


def wants_stream(request: Request, body: ChatRequest) -> bool:
    return body.stream or "text/event-stream" in request.headers.get("accept", "")


@router.post(
    "/chat", response_model=Answer, summary="Ask a question with cited answers", responses={200: _SSE_DOC}
)
def chat(
    body: ChatRequest,
    request: Request,
    principal: Principal = Depends(require_permission("chat:ask")),
    c: Any = Depends(get_container),
) -> Answer | StreamingResponse:
    options = body.options.model_dump(exclude_none=True) if body.options else None
    if wants_stream(request, body):
        return sse_response(
            request, c.pipeline.stream(body.question, principal, session_id=body.session_id, options=options)
        )
    with span("docthread.chat", tenant=principal.tenant_id):
        return c.pipeline.ask(body.question, principal, session_id=body.session_id, options=options)
