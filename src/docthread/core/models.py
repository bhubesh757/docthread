"""Domain types shared by every layer."""

from __future__ import annotations

import hashlib
import time
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


def sha256(text: str | bytes) -> str:
    data = text.encode() if isinstance(text, str) else text
    return hashlib.sha256(data).hexdigest()


class Principal(BaseModel):
    """Who is calling. Every search and write is filtered by tenant_id and groups (ABAC)."""

    user_id: str
    tenant_id: str
    role: Literal["owner", "admin", "member", "viewer", "service"] = "member"
    groups: list[str] = Field(default_factory=list)
    auth_method: Literal["api_key", "jwt", "oidc", "anonymous", "internal"] = "internal"

    def can(self, permission: str) -> bool:
        from docthread.auth.rbac import has_permission

        return has_permission(self.role, permission)

    def visible_groups(self) -> list[str]:
        return sorted(set(self.groups) | {"public"})


class Document(BaseModel):
    """A loaded source before chunking: one file, page or table."""

    text: str
    source: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class Chunk(BaseModel):
    id: str
    text: str
    source: str
    tenant_id: str
    groups: list[str] = Field(default_factory=lambda: ["public"])
    metadata: dict[str, Any] = Field(default_factory=dict)
    embedding: list[float] | None = None

    @property
    def citation_label(self) -> str:
        page = self.metadata.get("page")
        section = self.metadata.get("section")
        parts = [self.source]
        if page is not None:
            parts.append(f"p.{page}")
        if section:
            parts.append(str(section))
        return " · ".join(parts)


class ScoredChunk(BaseModel):
    chunk: Chunk
    score: float
    retriever: str = "hybrid"
    rank: int = 0


class SearchFilter(BaseModel):
    tenant_id: str
    groups: list[str] = Field(default_factory=lambda: ["public"])
    sources: list[str] | None = None
    file_types: list[str] | None = None
    page_min: int | None = None
    page_max: int | None = None

    def matches(self, chunk: Chunk) -> bool:
        if chunk.tenant_id != self.tenant_id:
            return False
        if "*" not in self.groups and not set(chunk.groups) & set(self.groups):
            return False
        if self.sources and chunk.source not in self.sources:
            return False
        if self.file_types and chunk.metadata.get("file_type") not in self.file_types:
            return False
        page = chunk.metadata.get("page")
        if self.page_min is not None and (page is None or page < self.page_min):
            return False
        return not (self.page_max is not None and (page is None or page > self.page_max))


class Citation(BaseModel):
    chunk_id: str
    source: str
    label: str
    quote: str = ""
    score: float = 0.0


class Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    model: str = ""

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            cost_usd=round(self.cost_usd + other.cost_usd, 6),
            model=other.model or self.model,
        )


class Answer(BaseModel):
    answer: str
    citations: list[Citation] = Field(default_factory=list)
    confidence: float = 0.0
    route: str = "documents"
    grounded: bool = True
    grounding_score: float = 1.0
    cached: bool = False
    refused: bool = False
    usage: Usage = Field(default_factory=Usage)
    request_id: str = ""
    session_id: str | None = None
    trace: list[dict[str, Any]] = Field(default_factory=list)
    latency_ms: float = 0.0


class Timer:
    def __init__(self) -> None:
        self.start = time.perf_counter()

    @property
    def ms(self) -> float:
        return round((time.perf_counter() - self.start) * 1000, 2)
