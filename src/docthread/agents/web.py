"""Web search (course branch 09): a fallback for fresh public information.

Off unless DOCTHREAD_WEB_SEARCH_ENABLED=true or the request sets options.web. Results become ScoredChunks with
metadata origin=web and pass through the same guardrail screening as documents (web pages are untrusted).
Backends: FakeWebSearch (mock mode, canned made-up results), Tavily (TAVILY_API_KEY), DuckDuckGo HTML.
"""

from __future__ import annotations

import html
import os
import re
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from docthread.core.errors import ProviderError
from docthread.core.models import Chunk, ScoredChunk, sha256
from docthread.core.text import overlap_ratio


@dataclass
class WebResult:
    title: str
    url: str
    snippet: str


class WebSearch(Protocol):
    name: str

    def search(self, query: str, k: int = 5) -> list[WebResult]: ...


_CANNED = [
    WebResult(
        "Regional grid operator publishes winter outlook (example)",
        "https://example.com/news/grid-winter-outlook",
        "The made-up regional grid operator expects demand to peak in January "
        "and has extra reserve capacity.",
    ),
    WebResult(
        "Energy price index rises 2% this month (example)",
        "https://example.com/news/energy-price-index",
        "A fictional energy price index rose 2% this month, driven by higher wholesale gas prices.",
    ),
    WebResult(
        "Storm warning for coastal regions (example)",
        "https://example.com/weather/storm-warning",
        "Forecasters in this made-up example warn of wind gusts up to 90 km/h in coastal regions today.",
    ),
    WebResult(
        "Smart meter adoption reaches 70% (example)",
        "https://example.com/reports/smart-meters",
        "An invented industry report says 70% of homes now have smart meters, up from 55% two years ago.",
    ),
]


class FakeWebSearch:
    """Offline, deterministic. Ranks a few canned made-up results by term overlap."""

    name = "fake"

    def search(self, query: str, k: int = 5) -> list[WebResult]:
        ranked = sorted(_CANNED, key=lambda r: -overlap_ratio(query, f"{r.title} {r.snippet}"))
        return ranked[:k]


class TavilySearch:
    name = "tavily"

    def __init__(self, api_key: str, client: httpx.Client | None = None) -> None:
        self.api_key = api_key
        self.client = client or httpx.Client(timeout=15.0)

    def search(self, query: str, k: int = 5) -> list[WebResult]:
        try:
            r = self.client.post(
                "https://api.tavily.com/search",
                json={"api_key": self.api_key, "query": query, "max_results": k},
            )
        except httpx.HTTPError as exc:
            raise ProviderError(f"tavily: {exc}") from exc
        if r.status_code >= 400:
            raise ProviderError(f"tavily: HTTP {r.status_code}")
        return [
            WebResult(x.get("title", ""), x.get("url", ""), x.get("content", ""))
            for x in r.json().get("results", [])
        ][:k]


_DDG_RESULT = re.compile(
    r'<a[^>]+class="result__a"[^>]+href="(?P<href>[^"]+)"[^>]*>(?P<title>.*?)</a>.*?'
    r'class="result__snippet"[^>]*>(?P<snippet>.*?)</a>',
    re.S,
)
_TAGS = re.compile(r"<[^>]+>")


def _clean(fragment: str) -> str:
    return html.unescape(_TAGS.sub("", fragment)).strip()


def _ddg_url(href: str) -> str:
    """DuckDuckGo wraps result links as /l/?uddg=<real url>."""
    if href.startswith("//"):
        href = "https:" + href
    qs = parse_qs(urlparse(href).query)
    return unquote(qs["uddg"][0]) if "uddg" in qs else href


def parse_ddg_html(page: str, k: int = 5) -> list[WebResult]:
    out = []
    for m in _DDG_RESULT.finditer(page):
        out.append(WebResult(_clean(m["title"]), _ddg_url(html.unescape(m["href"])), _clean(m["snippet"])))
        if len(out) >= k:
            break
    return out


class DuckDuckGoSearch:
    name = "duckduckgo"

    def __init__(self, client: httpx.Client | None = None) -> None:
        self.client = client or httpx.Client(timeout=15.0, headers={"User-Agent": "docthread/1.0"})

    def search(self, query: str, k: int = 5) -> list[WebResult]:
        try:
            r = self.client.post("https://html.duckduckgo.com/html/", data={"q": query})
        except httpx.HTTPError as exc:
            raise ProviderError(f"duckduckgo: {exc}") from exc
        if r.status_code >= 400:
            raise ProviderError(f"duckduckgo: HTTP {r.status_code}")
        return parse_ddg_html(r.text, k)


def build_web_search(settings: Any) -> WebSearch:
    if getattr(settings, "is_mock", True):
        return FakeWebSearch()
    provider = getattr(settings, "web_search_provider", "auto")
    key = os.environ.get("TAVILY_API_KEY")
    if provider == "tavily" or (provider == "auto" and key):
        if not key:
            raise ProviderError("TAVILY_API_KEY is not set")
        return TavilySearch(key)
    if provider == "fake":
        return FakeWebSearch()
    return DuckDuckGoSearch()


def to_chunks(results: list[WebResult], tenant_id: str, query: str) -> list[ScoredChunk]:
    out = []
    for i, r in enumerate(results):
        text = f"{r.title}\n{r.snippet}".strip()
        chunk = Chunk(
            id="w_" + sha256(f"{tenant_id}|{r.url}|{text}")[:12],
            text=text,
            source=r.url or r.title,
            tenant_id=tenant_id,
            groups=["public"],
            metadata={"origin": "web", "url": r.url, "title": r.title, "file_type": "web"},
        )
        out.append(
            ScoredChunk(chunk=chunk, score=round(overlap_ratio(query, text), 4), retriever="web", rank=i + 1)
        )
    return out


def web_chunks(c: Any, query: str, tenant_id: str, k: int = 5) -> list[ScoredChunk]:
    """Search the web through the container's backend. Never raises: a failed search returns []."""
    try:
        results = c.web_search.search(query, k)
    except (ProviderError, httpx.HTTPError):
        return []
    return to_chunks(results, tenant_id, query)
