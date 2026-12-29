"""AsyncClient mirrors the sync client: ask, stream, upload with polling, retries and errors."""

from __future__ import annotations

import httpx
import pytest

from docthread_sdk import AsyncClient, NotFoundError
from docthread_sdk.models import DoneEvent, IngestResult, TokenEvent


async def test_async_ask_and_info(aclient, api, answer_json) -> None:
    api.json("POST", "/v1/chat", answer_json).json("GET", "/v1/info", {"mode": "mock"})
    async with aclient as c:
        answer = await c.chat.ask("q", top_k=2)
        info = await c.info()
    assert answer.grounded and info.mode == "mock"
    assert api.requests[0].headers["authorization"] == "Bearer sk_live_test"


async def test_async_stream(aclient, api, make_sse, answer_json) -> None:
    api.add(
        "POST",
        "/v1/chat",
        httpx.Response(200, content=make_sse(("token", {"text": "Hi"}), ("done", answer_json))),
    )
    events = [e async for e in aclient.chat.stream("q")]
    assert isinstance(events[0], TokenEvent) and isinstance(events[1], DoneEvent)
    await aclient.close()


async def test_async_upload_waits(aclient, api, sleeps) -> None:
    api.json("POST", "/v1/documents", {"job_id": "j", "source": "a.md", "status": "queued"}, 202)
    api.add(
        "GET",
        "/v1/jobs/j",
        httpx.Response(200, json={"id": "j", "status": "running"}),
        httpx.Response(
            200, json={"id": "j", "status": "succeeded", "result": [{"source": "a.md", "chunks": 3}]}
        ),
    )
    result = await aclient.documents.upload(b"# A", filename="a.md", groups="public")
    assert isinstance(result, IngestResult) and result.chunks == 3 and sleeps == [0.5]


async def test_async_retry_and_error(aclient, api, sleeps) -> None:
    api.add(
        "GET",
        "/v1/sessions/s_x",
        httpx.Response(503, json={}),
        httpx.Response(404, json={"error": {"code": "not_found", "message": "no session"}}),
    )
    with pytest.raises(NotFoundError, match="no session"):
        await aclient.sessions.get("s_x")
    assert len(sleeps) == 1


async def test_async_resources_smoke(aclient, api) -> None:
    api.json("GET", "/v1/admin/stats", {"documents": 2})
    api.json("POST", "/v1/api-keys", {"id": "k", "key": "sk_live_new"})
    api.json("POST", "/v1/search", {"results": []})
    api.json("POST", "/v1/feedback", {})
    api.json("GET", "/v1/documents", [{"source": "a.md"}])
    api.json("POST", "/v1/sessions", {"id": "s"})
    api.json("POST", "/v1/eval/run", {"metrics": {"mrr": 1.0}})
    assert (await aclient.admin.stats()).documents == 2
    assert (await aclient.admin.api_keys.create("k")).key == "sk_live_new"
    assert len(await aclient.search("q")) == 0
    await aclient.feedback.send("r", "up")
    assert (await aclient.documents.list())[0].source == "a.md"
    assert (await aclient.sessions.create()).id == "s"
    assert (await aclient.eval.run()).metrics["mrr"] == 1.0


async def test_async_auto_refresh(api) -> None:
    c = AsyncClient(
        "http://docthread.test",
        api_key="sk_live_k",
        auto_refresh=True,
        transport=httpx.MockTransport(api.handler),
    )
    api.json("POST", "/v1/auth/token", {"access_token": "jwt.a", "expires_in": 900})
    api.json("GET", "/v1/auth/me", {"user_id": "u", "tenant_id": "t", "role": "viewer"})
    assert (await c.auth.me()).role == "viewer"
    assert api.requests[-1].headers["authorization"] == "Bearer jwt.a"
