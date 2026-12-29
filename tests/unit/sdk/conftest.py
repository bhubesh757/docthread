"""Fixtures for SDK tests: a tiny scripted fake of the DocThread API on top of httpx.MockTransport."""

from __future__ import annotations

import json
from collections import defaultdict, deque
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from docthread_sdk import AsyncClient, Client

Handler = Callable[[httpx.Request], httpx.Response]


class FakeAPI:
    """Route ``(METHOD, path)`` to queued responses; the last queued response repeats."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], deque[Any]] = defaultdict(deque)
        self.requests: list[httpx.Request] = []

    def add(self, method: str, path: str, *responses: Any) -> FakeAPI:
        for resp in responses:
            self.routes[(method.upper(), path)].append(resp)
        return self

    def json(
        self, method: str, path: str, body: Any, status: int = 200, headers: dict | None = None
    ) -> FakeAPI:
        return self.add(method, path, httpx.Response(status, json=body, headers=headers or {}))

    def error(
        self,
        method: str,
        path: str,
        status: int,
        code: str,
        message: str = "boom",
        headers: dict | None = None,
        request_id: str = "req_test",
    ) -> FakeAPI:
        body = {"error": {"code": code, "message": message, "details": {"k": 1}, "request_id": request_id}}
        return self.add(method, path, httpx.Response(status, json=body, headers=headers or {}))

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        queue = self.routes.get((request.method, request.url.path))
        if not queue:
            return httpx.Response(404, json={"error": {"code": "not_found", "message": "no route"}})
        item = queue.popleft() if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(request)
        return item

    def last_json(self) -> Any:
        return json.loads(self.requests[-1].content)


def sse(*events: tuple[str, Any]) -> bytes:
    return "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events).encode()


ANSWER = {
    "answer": "A 2% late fee applies after 30 days [1].",
    "citations": [
        {
            "chunk_id": "c_1",
            "source": "billing-policy.md",
            "label": "billing-policy.md · Late payments",
            "quote": "A late fee of 2%",
            "score": 0.91,
        }
    ],
    "confidence": 0.82,
    "route": "documents",
    "grounded": True,
    "grounding_score": 0.77,
    "cached": False,
    "refused": False,
    "usage": {"prompt_tokens": 320, "completion_tokens": 40, "cost_usd": 0.0, "model": "fake"},
    "request_id": "req_1",
    "session_id": "s_1",
    "trace": [],
    "latency_ms": 12.5,
}


@pytest.fixture
def api() -> FakeAPI:
    return FakeAPI()


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
def client(api: FakeAPI, sleeps: list[float]) -> Client:
    c = Client("http://docthread.test", api_key="sk_live_test", transport=httpx.MockTransport(api.handler))
    c._sleep = sleeps.append  # never really sleep in tests
    return c


@pytest.fixture
def aclient(api: FakeAPI, sleeps: list[float]) -> AsyncClient:
    c = AsyncClient("http://docthread.test", api_key="sk_live_test", transport=httpx.MockTransport(api.handler))

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    c._sleep = fake_sleep
    return c


@pytest.fixture
def make_sse() -> Callable[..., bytes]:
    return sse


@pytest.fixture
def answer_json() -> dict[str, Any]:
    return json.loads(json.dumps(ANSWER))
