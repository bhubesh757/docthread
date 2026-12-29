"""One LLM protocol, several providers, a fallback chain.

Callers pass a `task` hint and structured `meta`. Real models ignore them and read the prompt;
the FakeLLM uses them to behave sensibly offline, so tests and demos need no API key.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from docthread.core.errors import CircuitOpen, ProviderError
from docthread.core.models import Usage
from docthread.core.text import count_tokens, overlap_ratio, sentences, terms
from docthread.observability.metrics import LLM_FALLBACKS, LLM_REQUESTS
from docthread.providers.reliability import CircuitBreaker, retry

Message = dict[str, str]

# USD per 1M tokens (input, output). Override per deployment in docs/15-performance.md.
PRICES: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.0),
    "claude-haiku": (0.80, 4.0),
    "claude-sonnet": (3.0, 15.0),
    "fake": (0.0, 0.0),
}


def price(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    key = next((k for k in PRICES if model.startswith(k)), None)
    pin, pout = PRICES.get(key or "", (0.0, 0.0))
    return round((prompt_tokens * pin + completion_tokens * pout) / 1_000_000, 6)


@dataclass
class LLMResult:
    text: str
    usage: Usage = field(default_factory=Usage)

    def json(self) -> dict[str, Any]:
        return parse_json(self.text)


def parse_json(text: str) -> dict[str, Any]:
    """Models wrap JSON in prose or fences; pull out the first object."""
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise ProviderError("model did not return JSON", details={"text": text[:200]})
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise ProviderError("model returned invalid JSON", details={"text": text[:200]}) from exc


class LLM(Protocol):
    name: str

    def complete(
        self,
        messages: list[Message],
        *,
        task: str = "chat",
        meta: dict[str, Any] | None = None,
        json_mode: bool = False,
        max_tokens: int = 800,
        temperature: float = 0.0,
    ) -> LLMResult: ...

    def stream(
        self,
        messages: list[Message],
        *,
        task: str = "chat",
        meta: dict[str, Any] | None = None,
        max_tokens: int = 800,
    ) -> Iterator[str]: ...


def _usage(model: str, messages: list[Message], out: str) -> Usage:
    p = sum(count_tokens(m["content"]) for m in messages)
    c = count_tokens(out)
    return Usage(prompt_tokens=p, completion_tokens=c, cost_usd=price(model, p, c), model=model)


# --------------------------------------------------------------------------- fake


def _weighted_overlap(question: str, text: str) -> float:
    """Share of the question's terms found in text; codes and numbers (E-101, 24) count three times."""
    q = set(terms(question))
    if not q:
        return 0.0
    t = set(terms(text))

    def w(x: str) -> int:
        return 3 if re.search(r"\d", x) else 1

    return sum(w(x) for x in q & t) / sum(w(x) for x in q)


class FakeLLM:
    """Deterministic, offline stand-in. Extractive answers with real citations, rule-based routing."""

    name = "fake"

    def __init__(self, fail_times: int = 0) -> None:
        self.calls: list[str] = []
        self.fail_times = fail_times

    def complete(
        self,
        messages: list[Message],
        *,
        task: str = "chat",
        meta: dict[str, Any] | None = None,
        json_mode: bool = False,
        max_tokens: int = 800,
        temperature: float = 0.0,
    ) -> LLMResult:
        self.calls.append(task)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise ProviderError("fake provider failure")
        meta = meta or {}
        handler = getattr(self, f"_t_{task}", self._t_chat)
        out = handler(messages, meta)
        text = json.dumps(out) if isinstance(out, dict) else str(out)
        return LLMResult(text=text, usage=_usage("fake", messages, text))

    def stream(
        self,
        messages: list[Message],
        *,
        task: str = "chat",
        meta: dict[str, Any] | None = None,
        max_tokens: int = 800,
    ) -> Iterator[str]:
        result = self.complete(messages, task=task, meta=meta).text
        text = result
        if task in ("answer", "answer_stream", "web_answer"):
            text = parse_json(result).get("answer", "")
        yield from re.findall(r"\S+\s*", text)

    # -- tasks
    def _t_chat(self, messages: list[Message], meta: dict[str, Any]) -> str:
        q = meta.get("question") or messages[-1]["content"]
        if re.search(r"\b(hi|hello|hey|thanks|thank you)\b", q, re.I):
            return "Hello! Ask me anything about your documents and I'll answer with sources."
        return "I can help with questions about your organisation's documents, data and policies."

    def _t_route(self, messages: list[Message], meta: dict[str, Any]) -> dict[str, Any]:
        q = (meta.get("question") or "").lower()
        arith = re.sub(r"(\d)\s*%\s*of\s*(\d)", r"\1*\2", q.replace("what is", "").replace("calculate", ""))
        if re.fullmatch(r"[\d\s.,+\-*/()%^x]+", arith.strip(" ?")) and re.search(r"\d", q):
            return {"route": "calculator", "reason": "arithmetic"}
        if re.search(
            r"\b(how many|count|total|sum|average|avg|top \d+|per region|by region|list all)\b", q
        ) and re.search(r"\b(outage|customer|bill|invoice|incident|ticket|region|payment)s?\b", q):
            return {"route": "sql", "reason": "aggregate over structured data"}
        if re.search(r"\b(today|latest news|current|weather|stock price)\b", q):
            return {"route": "web", "reason": "needs fresh public data"}
        if re.fullmatch(r"\s*(hi|hello|hey|thanks|thank you|good (morning|evening))[!. ]*", q):
            return {"route": "chat", "reason": "small talk"}
        return {"route": "documents", "reason": "question about internal knowledge"}

    def _t_rewrite(self, messages: list[Message], meta: dict[str, Any]) -> dict[str, Any]:
        q: str = meta.get("question", "")
        history: list[dict[str, str]] = meta.get("history") or []
        if history and re.search(r"\b(it|that|this|they|those|them|its)\b", q, re.I):
            last_user = next((h["content"] for h in reversed(history) if h["role"] == "user"), "")
            topic = " ".join(t for t in terms(last_user) if t not in terms(q))[:120]
            q = f"{q.rstrip('?')} (about {topic})?" if topic else q
        return {"query": q}

    def _t_multi_query(self, messages: list[Message], meta: dict[str, Any]) -> dict[str, Any]:
        q = meta.get("question", "")
        core = " ".join(terms(q))
        return {"queries": [q, core, f"policy for {core}"]}

    def _t_hyde(self, messages: list[Message], meta: dict[str, Any]) -> dict[str, Any]:
        q = meta.get("question", "")
        return {"passage": f"The answer to '{q}' is described in the policy: {' '.join(terms(q))}."}

    def _t_decompose(self, messages: list[Message], meta: dict[str, Any]) -> dict[str, Any]:
        q = meta.get("question", "")
        parts = [p.strip(" ?") + "?" for p in re.split(r"\band\b|;", q) if len(p.strip()) > 8]
        return {"questions": parts or [q]}

    def _t_grade(self, messages: list[Message], meta: dict[str, Any]) -> dict[str, Any]:
        score = overlap_ratio(meta.get("question", ""), meta.get("text", ""))
        return {"relevant": score >= 0.2, "score": round(score, 3)}

    def _t_rerank(self, messages: list[Message], meta: dict[str, Any]) -> dict[str, Any]:
        q = meta.get("question", "")
        return {"scores": [round(overlap_ratio(q, t), 4) for t in meta.get("texts", [])]}

    def _t_answer(self, messages: list[Message], meta: dict[str, Any]) -> dict[str, Any]:
        q: str = meta.get("question", "")
        chunks: list[dict[str, str]] = meta.get("chunks", [])
        scored: list[tuple[float, str, str]] = []
        for c in chunks:
            for s in sentences(c["text"]):
                ov = _weighted_overlap(q, s)
                if ov > 0:
                    scored.append((ov, s, c["id"]))
        scored.sort(key=lambda x: -x[0])
        if not scored or scored[0][0] < 0.25:
            return {
                "answer": "I don't know based on the documents I can see.",
                "citations": [],
                "confidence": 0.0,
            }
        best = scored[0][0]
        picked: list[tuple[str, str]] = []
        for ov, s, cid in scored:
            if ov >= best * 0.6 and all(s != p for p, _ in picked) and len(picked) < 3:
                picked.append((s, cid))
        ids = list(dict.fromkeys(cid for _, cid in picked))
        body = " ".join(f"{s} [{cid}]" for s, cid in picked)
        return {"answer": body, "citations": ids, "confidence": round(min(1.0, 0.4 + best * 0.6), 2)}

    def _t_summarize(self, messages: list[Message], meta: dict[str, Any]) -> str:
        text = meta.get("text", messages[-1]["content"])
        return " ".join(sentences(text)[:3])[:600]

    def _t_sql(self, messages: list[Message], meta: dict[str, Any]) -> dict[str, Any]:
        q = (meta.get("question") or "").lower()
        if "outage" in q and "region" in q:
            sql = "SELECT region, COUNT(*) AS outages FROM outages GROUP BY region ORDER BY outages DESC"
        elif "outage" in q:
            sql = "SELECT COUNT(*) AS outages FROM outages"
        elif re.search(r"overdue|unpaid", q):
            sql = "SELECT COUNT(*) AS overdue_bills FROM bills WHERE status = 'overdue'"
        elif "bill" in q or "invoice" in q or "payment" in q:
            sql = (
                "SELECT status, COUNT(*) AS bills, ROUND(SUM(amount), 2) AS total FROM bills GROUP BY status"
            )
        elif "customer" in q:
            sql = "SELECT COUNT(*) AS customers FROM customers"
        else:
            sql = "SELECT name FROM sqlite_master WHERE type = 'table'"
        return {"sql": sql}

    def _t_judge(self, messages: list[Message], meta: dict[str, Any]) -> dict[str, Any]:
        ans, ref = meta.get("answer", ""), meta.get("reference", "")
        score = max(overlap_ratio(ref, ans), overlap_ratio(ans, ref)) if ref else 0.5
        return {"score": round(score, 3), "reason": "term overlap with reference (offline judge)"}

    def _t_describe_image(self, messages: list[Message], meta: dict[str, Any]) -> str:
        return f"Image from {meta.get('source', 'a document')}: a chart or figure (offline description)."

    def _t_answer_stream(self, messages: list[Message], meta: dict[str, Any]) -> dict[str, Any]:
        return self._t_answer(messages, meta)

    def _t_web_answer(self, messages: list[Message], meta: dict[str, Any]) -> dict[str, Any]:
        return self._t_answer(messages, meta)


# --------------------------------------------------------------------------- real providers


def _limit_wait_s(status: int, body: str, cap: float = 65.0) -> float | None:
    """Seconds to wait when the provider names when a rate limit lifts, if that is soon."""
    if status != 429:
        return None
    try:
        at_ms = float(json.loads(body)["error"]["retryAtMs"])
    except (ValueError, KeyError, TypeError):
        return None
    wait = at_ms / 1000 - time.time()
    return max(wait, 0.0) + 1.0 if wait <= cap else None


class OpenAICompatLLM:
    """OpenAI chat completions API. Also works for Ollama (/v1), vLLM, LM Studio and Azure-style gateways."""

    def __init__(
        self,
        model: str,
        *,
        base_url: str = "https://api.openai.com/v1",
        api_key: str | None = None,
        timeout: float = 30.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.name = model
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.client = client or httpx.Client(timeout=timeout)
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    def _payload(
        self, messages: list[Message], json_mode: bool, max_tokens: int, temperature: float, stream: bool
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": stream,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        return body

    def complete(
        self,
        messages: list[Message],
        *,
        task: str = "chat",
        meta: dict[str, Any] | None = None,
        json_mode: bool = False,
        max_tokens: int = 800,
        temperature: float = 0.0,
    ) -> LLMResult:
        def post() -> httpx.Response:
            return self.client.post(
                f"{self.base_url}/chat/completions",
                headers=self.headers,
                json=self._payload(messages, json_mode, max_tokens, temperature, False),
            )

        try:
            r = post()
            wait = _limit_wait_s(r.status_code, r.text) if r.status_code == 429 else None
            if wait is not None:
                time.sleep(wait)
                r = post()
        except httpx.HTTPError as exc:
            raise ProviderError(f"{self.model}: {exc}") from exc
        if r.status_code >= 400:
            raise ProviderError(f"{self.model}: HTTP {r.status_code}", details={"body": r.text[:300]})
        data = r.json()
        text = data["choices"][0]["message"]["content"] or ""
        u = data.get("usage") or {}
        p, c = u.get("prompt_tokens", 0), u.get("completion_tokens", 0)
        return LLMResult(
            text,
            Usage(prompt_tokens=p, completion_tokens=c, cost_usd=price(self.model, p, c), model=self.model),
        )

    def stream(
        self,
        messages: list[Message],
        *,
        task: str = "chat",
        meta: dict[str, Any] | None = None,
        max_tokens: int = 800,
    ) -> Iterator[str]:
        body = self._payload(messages, False, max_tokens, 0.0, True)
        try:
            for attempt in (0, 1):
                with self.client.stream(
                    "POST", f"{self.base_url}/chat/completions", headers=self.headers, json=body
                ) as r:
                    if r.status_code >= 400:
                        if attempt == 0 and r.status_code == 429:
                            wait = _limit_wait_s(429, r.read().decode())
                            if wait is not None:
                                time.sleep(wait)
                                continue
                        raise ProviderError(f"{self.model}: HTTP {r.status_code}")
                    for line in r.iter_lines():
                        if not line.startswith("data: ") or line.endswith("[DONE]"):
                            continue
                        delta = json.loads(line[6:])["choices"][0]["delta"].get("content")
                        if delta:
                            yield delta
                    return
        except httpx.HTTPError as exc:
            raise ProviderError(f"{self.model}: {exc}") from exc


def _anthropic_content(content: Any) -> Any:
    """Translate OpenAI-style multi-part content (text + image_url data URLs) to Anthropic blocks."""
    if isinstance(content, str):
        return content
    blocks = []
    for part in content:
        if part.get("type") == "image_url":
            url = part["image_url"]["url"]
            if url.startswith("data:") and ";base64," in url:
                media, data = url[5:].split(";base64,", 1)
                blocks.append(
                    {"type": "image", "source": {"type": "base64", "media_type": media, "data": data}}
                )
            else:
                blocks.append({"type": "image", "source": {"type": "url", "url": url}})
        else:
            blocks.append({"type": "text", "text": part.get("text", "")})
    return blocks


class AnthropicLLM:
    """Anthropic Messages API over plain HTTP (no SDK dependency)."""

    def __init__(
        self,
        model: str,
        *,
        api_key: str | None,
        base_url: str = "https://api.anthropic.com/v1",
        timeout: float = 30.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.name = model
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.client = client or httpx.Client(timeout=timeout)
        self.headers = {"x-api-key": api_key or "", "anthropic-version": "2023-06-01"}

    def _split(self, messages: list[Message]) -> tuple[str, list[Any]]:
        system = "\n\n".join(str(m["content"]) for m in messages if m["role"] == "system")
        return system, [
            {"role": m["role"], "content": _anthropic_content(m["content"])}
            for m in messages
            if m["role"] != "system"
        ]

    def complete(
        self,
        messages: list[Message],
        *,
        task: str = "chat",
        meta: dict[str, Any] | None = None,
        json_mode: bool = False,
        max_tokens: int = 800,
        temperature: float = 0.0,
    ) -> LLMResult:
        system, msgs = self._split(messages)
        try:
            r = self.client.post(
                f"{self.base_url}/messages",
                headers=self.headers,
                json={
                    "model": self.model,
                    "system": system,
                    "messages": msgs,
                    "max_tokens": max_tokens,
                    "temperature": temperature,
                },
            )
        except httpx.HTTPError as exc:
            raise ProviderError(f"{self.model}: {exc}") from exc
        if r.status_code >= 400:
            raise ProviderError(f"{self.model}: HTTP {r.status_code}", details={"body": r.text[:300]})
        data = r.json()
        text = "".join(b.get("text", "") for b in data.get("content", []))
        u = data.get("usage") or {}
        p, c = u.get("input_tokens", 0), u.get("output_tokens", 0)
        return LLMResult(
            text,
            Usage(prompt_tokens=p, completion_tokens=c, cost_usd=price(self.model, p, c), model=self.model),
        )

    def stream(
        self,
        messages: list[Message],
        *,
        task: str = "chat",
        meta: dict[str, Any] | None = None,
        max_tokens: int = 800,
    ) -> Iterator[str]:
        yield self.complete(messages, task=task, meta=meta, max_tokens=max_tokens).text


# --------------------------------------------------------------------------- fallback chain


class ResilientLLM:
    """Tries each model in order. Each has its own retries and circuit breaker."""

    def __init__(
        self,
        models: list[LLM],
        *,
        max_retries: int = 2,
        breaker_threshold: int = 5,
        cooldown_s: float = 30.0,
        sleep: Any = None,
    ) -> None:
        if not models:
            raise ValueError("at least one model")
        self.models = models
        self.name = models[0].name
        self.max_retries = max_retries
        self.breakers = {m.name: CircuitBreaker(m.name, breaker_threshold, cooldown_s) for m in models}
        self._sleep = sleep
        self.last_model = self.name

    def complete(self, messages: list[Message], **kw: Any) -> LLMResult:
        errors: list[str] = []
        for i, m in enumerate(self.models):
            breaker = self.breakers[m.name]
            try:
                kwargs = {"attempts": self.max_retries + 1}
                if self._sleep is not None:
                    kwargs["sleep"] = self._sleep
                result = retry(
                    lambda m=m, breaker=breaker: breaker.call(lambda: m.complete(messages, **kw)), **kwargs
                )
                self.last_model = m.name
                LLM_REQUESTS.labels(m.name, "ok").inc()
                return result
            except (ProviderError, CircuitOpen) as exc:
                errors.append(f"{m.name}: {exc}")
                LLM_REQUESTS.labels(m.name, "error").inc()
                if i + 1 < len(self.models):
                    LLM_FALLBACKS.labels(m.name, self.models[i + 1].name).inc()
        raise ProviderError("all models failed", details={"errors": errors})

    def stream(self, messages: list[Message], **kw: Any) -> Iterator[str]:
        """Falls back only before the first token; once text has been sent, a failure is raised."""
        errors: list[str] = []
        for i, m in enumerate(self.models):
            breaker = self.breakers[m.name]
            if breaker.state == "open":
                errors.append(f"{m.name}: circuit open")
                continue
            try:
                it = m.stream(messages, **kw)
                first = next(it, None)
            except ProviderError as exc:
                breaker.record_failure()
                errors.append(f"{m.name}: {exc}")
                LLM_REQUESTS.labels(m.name, "error").inc()
                if i + 1 < len(self.models):
                    LLM_FALLBACKS.labels(m.name, self.models[i + 1].name).inc()
                continue
            self.last_model = m.name
            if first is not None:
                yield first
            try:
                yield from it
            except ProviderError:
                breaker.record_failure()
                LLM_REQUESTS.labels(m.name, "error").inc()
                raise
            breaker.record_success()
            LLM_REQUESTS.labels(m.name, "ok").inc()
            return
        raise ProviderError("all models failed", details={"errors": errors})


def build_llm(settings: Any) -> ResilientLLM:
    key = settings.llm_api_key.get_secret_value() if settings.llm_api_key else None
    names = [settings.llm_model, *settings.llm_fallback_models]

    def make(model: str) -> LLM:
        if settings.is_mock or settings.llm_provider == "fake":
            return FakeLLM()
        if settings.llm_provider == "anthropic":
            return AnthropicLLM(model, api_key=key, timeout=settings.llm_timeout_s)
        base = settings.llm_base_url or (
            "http://localhost:11434/v1" if settings.llm_provider == "ollama" else "https://api.openai.com/v1"
        )
        return OpenAICompatLLM(model, base_url=base, api_key=key, timeout=settings.llm_timeout_s)

    models = [make(n) for n in (names if not settings.is_mock else ["fake"])]
    return ResilientLLM(models, max_retries=settings.llm_max_retries)
