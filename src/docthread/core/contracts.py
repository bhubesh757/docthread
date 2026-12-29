"""Interfaces between layers, with null implementations so each layer can run and be tested alone.

The container (docthread.container) wires real implementations when they are available.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from docthread.core.models import Answer, Principal, ScoredChunk


@dataclass
class GuardResult:
    allowed: bool = True
    text: str = ""  # possibly redacted text to use downstream
    reasons: list[str] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)  # e.g. prompt_injection, pii, jailbreak, toxicity


class GuardrailsPort(Protocol):
    def check_input(self, text: str, principal: Principal) -> GuardResult: ...

    def screen_retrieved(self, chunks: list[ScoredChunk]) -> list[ScoredChunk]: ...

    def check_output(self, answer: Answer, chunks: list[ScoredChunk]) -> Answer: ...


class CachePort(Protocol):
    def get(self, question: str, principal: Principal) -> Answer | None: ...

    def put(self, question: str, principal: Principal, answer: Answer) -> None: ...

    def invalidate_tenant(self, tenant_id: str) -> None: ...


class BudgetPort(Protocol):
    def check(self, principal: Principal) -> None:
        """Raise BudgetExceeded when the tenant's daily token or cost budget is spent."""

    def record(self, principal: Principal, usage: Any) -> None: ...


class NullGuardrails:
    def check_input(self, text: str, principal: Principal) -> GuardResult:
        return GuardResult(True, text)

    def screen_retrieved(self, chunks: list[ScoredChunk]) -> list[ScoredChunk]:
        return chunks

    def check_output(self, answer: Answer, chunks: list[ScoredChunk]) -> Answer:
        return answer


class NullCache:
    def get(self, question: str, principal: Principal) -> Answer | None:
        return None

    def put(self, question: str, principal: Principal, answer: Answer) -> None:
        return None

    def invalidate_tenant(self, tenant_id: str) -> None:
        return None


class NullBudget:
    def check(self, principal: Principal) -> None:
        return None

    def record(self, principal: Principal, usage: Any) -> None:
        return None
