import json
import time

import httpx

from docthread.providers import llm


def test_waits_for_a_short_rate_limit_then_retries(monkeypatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr(llm.time, "sleep", slept.append)
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, text=json.dumps({"error": {"retryAtMs": (time.time() + 5) * 1000}}))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    model = llm.OpenAICompatLLM("m", base_url="http://x", client=client)
    assert model.complete([{"role": "user", "content": "q"}]).text == "ok"
    assert len(calls) == 2 and 0 < slept[0] <= 7


def test_does_not_wait_for_a_long_rate_limit() -> None:
    body = json.dumps({"error": {"retryAtMs": (time.time() + 3600) * 1000}})
    assert llm._limit_wait_s(429, body) is None
    assert llm._limit_wait_s(429, "busy") is None
