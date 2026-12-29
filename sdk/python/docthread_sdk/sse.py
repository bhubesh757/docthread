"""A small, dependency-free Server-Sent Events parser.

The chat endpoint streams ``event: <name>\\ndata: <json>\\n\\n`` blocks. Network chunks can split a block
anywhere (even in the middle of a UTF-8 character), so :class:`SSEParser` buffers bytes and only emits
complete events. :func:`to_event` turns a raw ``(name, data)`` pair into a typed model.
"""

from __future__ import annotations

import codecs
import json
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from .models import (
    Answer,
    DoneEvent,
    ErrorEvent,
    MetaEvent,
    RetrievalEvent,
    RouteEvent,
    SourcesEvent,
    StreamEvent,
    TokenEvent,
    UnknownEvent,
)


@dataclass
class RawEvent:
    event: str
    data: str
    id: str | None = None


class SSEParser:
    """Incremental parser: call :meth:`feed` with each chunk; it yields every completed event."""

    def __init__(self) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._buffer = ""
        self._event = ""
        self._data: list[str] = []
        self._id: str | None = None

    def feed(self, chunk: bytes | str) -> Iterator[RawEvent]:
        text = self._decoder.decode(chunk) if isinstance(chunk, bytes) else chunk
        self._buffer += text.replace("\r\n", "\n").replace("\r", "\n")
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            event = self._line(line)
            if event is not None:
                yield event

    def flush(self) -> Iterator[RawEvent]:
        """Emit a final event when the stream ended without a trailing blank line."""
        self._buffer += self._decoder.decode(b"", final=True)
        if self._buffer:
            event = self._line(self._buffer)
            self._buffer = ""
            if event is not None:
                yield event
        event = self._line("")
        if event is not None:
            yield event

    def _line(self, line: str) -> RawEvent | None:
        if line == "":
            return self._dispatch()
        if line.startswith(":"):  # comment / keep-alive ping
            return None
        field, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if field == "event":
            self._event = value
        elif field == "data":
            self._data.append(value)
        elif field == "id":
            self._id = value
        return None

    def _dispatch(self) -> RawEvent | None:
        if not self._data and not self._event:
            return None
        event = RawEvent(event=self._event or "message", data="\n".join(self._data), id=self._id)
        self._event, self._data = "", []
        return event


_SIMPLE: dict[str, type[StreamEvent]] = {
    "meta": MetaEvent,
    "route": RouteEvent,
    "retrieval": RetrievalEvent,
    "token": TokenEvent,
    "sources": SourcesEvent,
    "error": ErrorEvent,
}


def _decode(data: str) -> Any:
    if not data:
        return {}
    try:
        return json.loads(data)
    except json.JSONDecodeError:
        return data


def to_event(raw: RawEvent) -> StreamEvent:
    """Map a raw SSE event to its typed model (unknown names become :class:`UnknownEvent`)."""
    payload = _decode(raw.data)
    if raw.event == "done" and isinstance(payload, dict):
        body = payload.get("answer") if isinstance(payload.get("answer"), dict) else payload
        return DoneEvent(answer=Answer.model_validate(body))
    cls = _SIMPLE.get(raw.event)
    if cls is not None and isinstance(payload, dict):
        fields = {k: v for k, v in payload.items() if k != "event"}
        return cls.model_validate(fields)
    if raw.event == "token" and isinstance(payload, str):
        return TokenEvent(text=payload)
    return UnknownEvent(event=raw.event, data=payload)
