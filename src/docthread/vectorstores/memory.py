"""In-process vector store with JSON persistence. Exact cosine search; fine up to ~100k chunks."""

from __future__ import annotations

import json
import math
import os
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from docthread.core.models import Chunk, ScoredChunk, SearchFilter
from docthread.vectorstores.base import summarize_sources


class MemoryVectorStore:
    name = "memory"

    def __init__(self, path: str | None = None) -> None:
        self.path = Path(path) if path else None
        self._chunks: dict[str, Chunk] = {}
        self._norms: dict[str, float] = {}
        self._lock = threading.RLock()
        if self.path and self.path.exists():
            for row in json.loads(self.path.read_text()):
                c = Chunk(**row)
                self._chunks[c.id] = c
                self._norms[c.id] = _norm(c.embedding or [])

    def _save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps([c.model_dump() for c in self._chunks.values()]))
        os.replace(tmp, self.path)

    def upsert(self, chunks: list[Chunk]) -> int:
        with self._lock:
            for c in chunks:
                if c.embedding is None:
                    raise ValueError(f"chunk {c.id} has no embedding")
                self._chunks[c.id] = c
                self._norms[c.id] = _norm(c.embedding)
            self._save()
        return len(chunks)

    def delete(self, *, tenant_id: str, source: str | None = None, chunk_ids: list[str] | None = None) -> int:
        with self._lock:
            ids = [
                cid
                for cid, c in self._chunks.items()
                if c.tenant_id == tenant_id
                and (source is None or c.source == source)
                and (chunk_ids is None or cid in chunk_ids)
            ]
            for cid in ids:
                self._chunks.pop(cid, None)
                self._norms.pop(cid, None)
            if ids:
                self._save()
        return len(ids)

    def search(self, vector: list[float], k: int, flt: SearchFilter) -> list[ScoredChunk]:
        qn = _norm(vector) or 1.0
        with self._lock:
            cands = [c for c in self._chunks.values() if flt.matches(c)]
            scored = []
            for c in cands:
                dot = sum(x * y for x, y in zip(vector, c.embedding or [], strict=False))
                scored.append((dot / (qn * (self._norms[c.id] or 1.0)), c))
        scored.sort(key=lambda t: -t[0])
        return [
            ScoredChunk(chunk=c, score=round(s, 6), retriever="vector", rank=i + 1)
            for i, (s, c) in enumerate(scored[:k])
        ]

    def get(self, chunk_ids: list[str], tenant_id: str) -> list[Chunk]:
        with self._lock:
            return [
                self._chunks[i]
                for i in chunk_ids
                if i in self._chunks and self._chunks[i].tenant_id == tenant_id
            ]

    def iter_chunks(self, tenant_id: str | None = None) -> Iterator[Chunk]:
        with self._lock:
            items = list(self._chunks.values())
        return (c for c in items if tenant_id is None or c.tenant_id == tenant_id)

    def list_sources(self, tenant_id: str, groups: list[str] | None = None) -> list[dict[str, Any]]:
        return summarize_sources(self.iter_chunks(tenant_id), groups)

    def health(self) -> dict[str, Any]:
        return {"ok": True, "backend": self.name, "chunks": len(self._chunks)}


def _norm(v: list[float]) -> float:
    return math.sqrt(sum(x * x for x in v))
