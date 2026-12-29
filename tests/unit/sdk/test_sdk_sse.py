"""SSE parser: framing, split chunks, comments, unicode and typed event mapping."""

from __future__ import annotations

import json

import pytest

from docthread_sdk.models import DoneEvent, ErrorEvent, MetaEvent, SourcesEvent, TokenEvent, UnknownEvent
from docthread_sdk.sse import RawEvent, SSEParser, to_event

STREAM = (
    b'event: meta\ndata: {"request_id": "req_1", "session_id": "s_1"}\n\n'
    b'event: token\ndata: {"text": "Hello "}\n\n'
    b": keep-alive\n\n"
    + 'event: token\ndata: {"text": "wörld ✓"}\n\n'.encode()
    + b'event: done\ndata: {"answer": "Hello w\\u00f6rld", "citations": []}\n\n'
)


def parse_all(chunks: list[bytes]) -> list[RawEvent]:
    parser = SSEParser()
    out: list[RawEvent] = []
    for chunk in chunks:
        out.extend(parser.feed(chunk))
    out.extend(parser.flush())
    return out


def test_parses_whole_stream() -> None:
    events = parse_all([STREAM])
    assert [e.event for e in events] == ["meta", "token", "token", "done"]
    assert json.loads(events[2].data)["text"] == "wörld ✓"


@pytest.mark.parametrize("size", [1, 2, 3, 5, 7, 13, 64])
def test_split_chunks_give_same_events(size: int) -> None:
    chunks = [STREAM[i : i + size] for i in range(0, len(STREAM), size)]
    assert parse_all(chunks) == parse_all([STREAM])


def test_every_split_point_including_inside_utf8() -> None:
    whole = parse_all([STREAM])
    for i in range(1, len(STREAM)):
        assert parse_all([STREAM[:i], STREAM[i:]]) == whole


def test_crlf_multiline_data_and_missing_final_blank_line() -> None:
    raw = b"event: token\r\ndata: line1\r\ndata: line2\r\n\r\nevent: done\ndata: {}"
    events = parse_all([raw])
    assert events[0].data == "line1\nline2"
    assert events[1].event == "done"


def test_default_event_name_and_id() -> None:
    events = parse_all([b"id: 7\ndata: hi\n\n"])
    assert events == [RawEvent(event="message", data="hi", id="7")]


def test_to_event_maps_types() -> None:
    assert isinstance(to_event(RawEvent("meta", '{"request_id": "r", "session_id": null}')), MetaEvent)
    token = to_event(RawEvent("token", '{"text": "abc"}'))
    assert isinstance(token, TokenEvent) and token.text == "abc"
    sources = to_event(
        RawEvent("sources", '{"citations": [{"source": "a.md", "label": "a.md", "score": 0.5}]}')
    )
    assert isinstance(sources, SourcesEvent) and sources.citations[0].source == "a.md"
    done = to_event(RawEvent("done", '{"answer": "ok", "confidence": 0.9}'))
    assert isinstance(done, DoneEvent) and done.answer.answer == "ok" and done.answer.confidence == 0.9
    err = to_event(RawEvent("error", '{"code": "provider_error", "message": "down"}'))
    assert isinstance(err, ErrorEvent) and err.code == "provider_error"


def test_done_event_accepts_wrapped_answer() -> None:
    done = to_event(RawEvent("done", '{"answer": {"answer": "wrapped"}}'))
    assert isinstance(done, DoneEvent) and done.answer.answer == "wrapped"


def test_unknown_and_non_json_events_are_kept() -> None:
    unknown = to_event(RawEvent("progress", '{"pct": 50}'))
    assert isinstance(unknown, UnknownEvent) and unknown.data == {"pct": 50}
    token = to_event(RawEvent("token", "plain text"))
    assert isinstance(token, TokenEvent) and token.text == "plain text"
