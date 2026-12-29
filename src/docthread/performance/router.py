"""Cost-aware model routing: cheap model for short, simple questions; strong model for long, complex ones.

The rule is deliberately simple and explainable (a score from 0 to 1):
- +0.35 when the question is long (more than 40 tokens), +0.15 when it is medium (more than 20)
- +0.30 for reasoning words: compare, analyse, explain why, trade-off, step by step, pros and cons, ...
- +0.15 for each extra sub-question (more than one "?", or "and" joining two asks), at most +0.30
- +0.20 when a conversation history is long (follow-ups need more context handling)
Score >= DOCTHREAD_ROUTER_COMPLEXITY_THRESHOLD (0.5) picks the strong model.

Models: DOCTHREAD_ROUTER_CHEAP_MODEL (default DOCTHREAD_LLM_MODEL) and DOCTHREAD_ROUTER_STRONG_MODEL (default the first
DOCTHREAD_LLM_FALLBACK_MODELS entry, else DOCTHREAD_LLM_MODEL). Prices live in docthread.providers.llm.PRICES.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from docthread.core.text import count_tokens
from docthread.providers.llm import price

_REASONING = re.compile(
    r"\b(?:compare|comparison|contrast|analy[sz]e|analysis|explain why|why does|why do|trade-?offs?|"
    r"step by step|pros and cons|evaluate|recommend|which is better|implications?|root cause|"
    r"summari[sz]e all|plan)\b",
    re.I,
)


@dataclass(frozen=True)
class RouteChoice:
    model: str
    tier: str  # cheap | strong
    complexity: float
    reasons: tuple[str, ...]


def complexity(question: str, history_tokens: int = 0) -> tuple[float, list[str]]:
    q = question or ""
    score, why = 0.0, []
    tokens = count_tokens(q)
    if tokens > 40:
        score += 0.35
        why.append(f"long question ({tokens} tokens)")
    elif tokens > 20:
        score += 0.15
        why.append(f"medium question ({tokens} tokens)")
    if _REASONING.search(q):
        score += 0.3
        why.append("needs reasoning")
    parts = max(q.count("?") - 1, 0) + len(
        re.findall(r"\?\s*and\b|\band (?:also|then|what|how|why|when)\b", q, re.I)
    )
    if parts:
        score += min(0.3, 0.15 * parts)
        why.append(f"{parts + 1} sub-questions")
    if history_tokens > 600:
        score += 0.2
        why.append("long conversation")
    return round(min(1.0, score), 3), why


def route(question: str, settings: Any, history_tokens: int = 0) -> RouteChoice:
    cheap = getattr(settings, "router_cheap_model", None) or settings.llm_model
    fallbacks = list(getattr(settings, "llm_fallback_models", []) or [])
    strong = getattr(settings, "router_strong_model", None) or (
        fallbacks[0] if fallbacks else settings.llm_model
    )
    threshold = float(getattr(settings, "router_complexity_threshold", 0.5) or 0.5)
    score, why = complexity(question, history_tokens)
    if score >= threshold:
        return RouteChoice(strong, "strong", score, tuple(why))
    return RouteChoice(cheap, "cheap", score, tuple(why) or ("short, simple question",))


def choose_model(question: str, settings: Any, history_tokens: int = 0) -> str:
    """Model name to use for this question."""
    return route(question, settings, history_tokens).model


def estimate_cost(model: str, prompt_tokens: int, completion_tokens: int = 300) -> float:
    """Rough USD for one call; useful to show the saving of routing in the admin UI."""
    return price(model, prompt_tokens, completion_tokens)


class ModelRouter:
    """Object form for the container: ModelRouter(settings).choose(question)."""

    def __init__(self, settings: Any) -> None:
        self.settings = settings

    def choose(self, question: str, history_tokens: int = 0) -> RouteChoice:
        return route(question, self.settings, history_tokens)
