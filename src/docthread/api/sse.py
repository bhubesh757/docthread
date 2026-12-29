"""Server-Sent Events: `event: <name>\\ndata: <json>\\n\\n`, fed from a sync generator off the event loop."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Iterable, Iterator
from typing import Any

from fastapi import Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import iterate_in_threadpool

from docthread.core.errors import DocThreadError

log = logging.getLogger("docthread.api.sse")
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"}


def format_event(event: str, data: Any) -> str:
    payload = json.dumps(data, default=str, ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n"


def _guarded(events: Iterable[dict[str, Any]]) -> Iterator[str]:
    """Format each pipeline event; turn a failure mid-stream into one `error` event."""
    try:
        for ev in events:
            data = ev.get("data", {})
            yield format_event(
                str(ev.get("event", "message")), data.model_dump() if hasattr(data, "model_dump") else data
            )
    except DocThreadError as exc:
        yield format_event("error", {"code": exc.code, "message": exc.message})
    except Exception:  # noqa: BLE001 - never leak a trace into the stream
        log.exception("stream failed")
        yield format_event("error", {"code": "internal_error", "message": "Internal server error"})


async def _until_disconnect(request: Request, events: Iterable[dict[str, Any]]) -> AsyncIterator[str]:
    iterator = _guarded(events)
    try:
        async for chunk in iterate_in_threadpool(iterator):
            if await request.is_disconnected():
                log.info("client disconnected; stopping stream")
                break
            yield chunk
    finally:
        close = getattr(iterator, "close", None)
        if close:
            close()
        inner_close = getattr(events, "close", None)
        if inner_close:
            inner_close()


def sse_response(request: Request, events: Iterable[dict[str, Any]]) -> StreamingResponse:
    return StreamingResponse(
        _until_disconnect(request, events), media_type="text/event-stream", headers=SSE_HEADERS
    )
