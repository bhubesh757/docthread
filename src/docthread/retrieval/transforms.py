"""Query transforms (course branch 04): turn one user question into the queries we actually search with.

- none:        search the question as typed.
- rewrite:     make it standalone and search-friendly (uses the conversation, if any).
- multi-query: the question plus a few paraphrases; results are unioned.
- hyde:        embed a hypothetical answer passage instead of the question (BM25 still uses the question).
- decompose:   split a compound question into sub-questions; results are interleaved so each part is covered.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from docthread.core.models import Usage
from docthread.retrieval.llmcall import call_json

TRANSFORMS = ("none", "rewrite", "multi-query", "hyde", "decompose")
MAX_QUERIES = 4


@dataclass
class QueryPlan:
    """What to search. `embed_texts[i]` is what gets embedded for `queries[i]` (differs only for HyDE)."""

    transform: str
    original: str
    queries: list[str]
    embed_texts: list[str]
    combine: Literal["union", "interleave"] = "union"
    usage: Usage = field(default_factory=Usage)
    note: str = ""


def format_history(history: list[dict[str, str]] | str | None) -> str:
    if not history:
        return "(none)"
    if isinstance(history, str):
        return history
    return "\n".join(f"{h.get('role', 'user')}: {h.get('content', '')}" for h in history)


def _history_list(history: list[dict[str, str]] | str | None) -> list[dict[str, str]]:
    return history if isinstance(history, list) else []


def _dedupe(items: list[str], limit: int = MAX_QUERIES) -> list[str]:
    seen: dict[str, str] = {}
    for q in items:
        q = str(q).strip()
        if q and q.lower() not in seen:
            seen[q.lower()] = q
    return list(seen.values())[:limit]


class QueryTransformer:
    def __init__(self, c: Any) -> None:
        self.c = c

    def plan(
        self, query: str, transform: str | None = None, history: list[dict[str, str]] | str | None = None
    ) -> QueryPlan:
        name = (transform or getattr(self.c.settings, "query_transform", "none") or "none").replace("_", "-")
        if name not in TRANSFORMS:
            name = "none"
        handler = {
            "none": self._none,
            "rewrite": self._rewrite,
            "multi-query": self._multi,
            "hyde": self._hyde,
            "decompose": self._decompose,
        }[name]
        return handler(query, history)

    def _none(self, q: str, history: Any) -> QueryPlan:
        return QueryPlan("none", q, [q], [q])

    def _rewrite(self, q: str, history: Any) -> QueryPlan:
        meta = {"question": q, "history": _history_list(history)}
        data, usage = call_json(self.c, "rewrite@v1", "rewrite", meta, history=format_history(history))
        new_q = str((data or {}).get("query") or q).strip() or q
        return QueryPlan(
            "rewrite", q, [new_q], [new_q], usage=usage, note="" if data else "fallback: original query"
        )

    def _multi(self, q: str, history: Any) -> QueryPlan:
        data, usage = call_json(self.c, "multi_query@v1", "multi_query", {"question": q})
        queries = _dedupe([q, *((data or {}).get("queries") or [])])
        return QueryPlan("multi-query", q, queries, list(queries), "union", usage)

    def _hyde(self, q: str, history: Any) -> QueryPlan:
        data, usage = call_json(self.c, "hyde@v1", "hyde", {"question": q})
        passage = str((data or {}).get("passage") or "").strip()
        return QueryPlan(
            "hyde", q, [q], [passage or q], usage=usage, note="" if passage else "fallback: no passage"
        )

    def _decompose(self, q: str, history: Any) -> QueryPlan:
        data, usage = call_json(self.c, "decompose@v1", "decompose", {"question": q})
        parts = _dedupe([str(p) for p in (data or {}).get("questions") or []], 3) or [q]
        return QueryPlan("decompose", q, parts, list(parts), "interleave", usage)
