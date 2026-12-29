"""Vector store contract.

Every implementation must apply SearchFilter inside the search (tenant isolation).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, Protocol

from docthread.core.models import Chunk, ScoredChunk, SearchFilter


class VectorStore(Protocol):
    name: str

    def upsert(self, chunks: list[Chunk]) -> int: ...

    def delete(
        self, *, tenant_id: str, source: str | None = None, chunk_ids: list[str] | None = None
    ) -> int: ...

    def search(self, vector: list[float], k: int, flt: SearchFilter) -> list[ScoredChunk]: ...

    def get(self, chunk_ids: list[str], tenant_id: str) -> list[Chunk]: ...

    def iter_chunks(self, tenant_id: str | None = None) -> Iterator[Chunk]: ...

    def list_sources(self, tenant_id: str, groups: list[str] | None = None) -> list[dict[str, Any]]: ...

    def health(self) -> dict[str, Any]: ...


def summarize_sources(chunks: Iterator[Chunk], groups: list[str] | None) -> list[dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for c in chunks:
        if groups is not None and not set(c.groups) & set(groups):
            continue
        s = out.setdefault(
            c.source,
            {
                "source": c.source,
                "chunks": 0,
                "groups": sorted(c.groups),
                "file_type": c.metadata.get("file_type"),
                "content_hash": c.metadata.get("content_hash"),
                "ingested_at": c.metadata.get("ingested_at"),
            },
        )
        s["chunks"] += 1
    return sorted(out.values(), key=lambda s: s["source"])
