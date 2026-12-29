"""Qdrant backend (pip install 'docthread[qdrant]').

DOCTHREAD_VECTOR_URL=http://qdrant:6333 uses a Qdrant server; without it Qdrant runs embedded at
<data_dir>/qdrant (or in memory when env=test). The tenant_id payload field gets a keyword index, so the
tenant filter is cheap even with millions of points. Point ids are UUIDv5 of the chunk id (Qdrant only
accepts UUIDs or integers).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from docthread.core.models import Chunk, ScoredChunk, SearchFilter
from docthread.vectorstores.base import summarize_sources

_NS = uuid.UUID("6f1b6a52-6c1e-4f0e-9f3e-5a7c2b9d0e11")
PAGE_SIZE = 256


def point_id(chunk_id: str) -> str:
    return str(uuid.uuid5(_NS, chunk_id))


class QdrantVectorStore:
    name = "qdrant"

    def __init__(
        self, settings: Any, *, client: Any = None, models: Any = None, collection: str | None = None
    ) -> None:
        if models is None:
            from qdrant_client import models as qmodels  # optional extra

            models = qmodels
        self.m = models
        self.settings = settings
        self.collection = collection or settings.collection
        self.dim = int(getattr(settings, "embedding_dim", 384))
        self.client = client or self._make_client(settings)
        self._ensure_collection()

    @staticmethod
    def _make_client(settings: Any) -> Any:
        from qdrant_client import QdrantClient

        if settings.vector_url:
            return QdrantClient(url=settings.vector_url, timeout=10)
        if settings.env == "test":
            return QdrantClient(location=":memory:")
        return QdrantClient(path=str(Path(settings.data_dir) / "qdrant"))

    def _ensure_collection(self) -> None:
        m = self.m
        if not self.client.collection_exists(self.collection):
            self.client.create_collection(
                self.collection, vectors_config=m.VectorParams(size=self.dim, distance=m.Distance.COSINE)
            )
            for field, schema in (
                ("tenant_id", m.PayloadSchemaType.KEYWORD),
                ("source", m.PayloadSchemaType.KEYWORD),
                ("groups", m.PayloadSchemaType.KEYWORD),
                ("page", m.PayloadSchemaType.INTEGER),
            ):
                self.client.create_payload_index(self.collection, field_name=field, field_schema=schema)

    # ------------------------------------------------------------------ filters

    def build_filter(self, flt: SearchFilter) -> Any:
        m = self.m
        must = [m.FieldCondition(key="tenant_id", match=m.MatchValue(value=flt.tenant_id))]
        if "*" not in flt.groups:
            must.append(m.FieldCondition(key="groups", match=m.MatchAny(any=list(flt.groups))))
        if flt.sources:
            must.append(m.FieldCondition(key="source", match=m.MatchAny(any=list(flt.sources))))
        if flt.file_types:
            must.append(m.FieldCondition(key="file_type", match=m.MatchAny(any=list(flt.file_types))))
        if flt.page_min is not None or flt.page_max is not None:
            must.append(m.FieldCondition(key="page", range=m.Range(gte=flt.page_min, lte=flt.page_max)))
        return m.Filter(must=must)

    def _scope(self, tenant_id: str, source: str | None = None, chunk_ids: list[str] | None = None) -> Any:
        m = self.m
        must = [m.FieldCondition(key="tenant_id", match=m.MatchValue(value=tenant_id))]
        if source is not None:
            must.append(m.FieldCondition(key="source", match=m.MatchValue(value=source)))
        if chunk_ids is not None:
            must.append(m.FieldCondition(key="chunk_id", match=m.MatchAny(any=list(chunk_ids))))
        return m.Filter(must=must)

    # ------------------------------------------------------------------ mapping

    @staticmethod
    def payload(c: Chunk) -> dict[str, Any]:
        page = c.metadata.get("page")
        return {
            "chunk_id": c.id,
            "tenant_id": c.tenant_id,
            "source": c.source,
            "groups": list(c.groups),
            "text": c.text,
            "file_type": c.metadata.get("file_type"),
            "page": page if isinstance(page, int) else None,
            "metadata": c.metadata,
        }

    @staticmethod
    def to_chunk(payload: dict[str, Any], vector: Any = None) -> Chunk:
        if isinstance(vector, dict):  # named vectors
            vector = next(iter(vector.values()), None)
        return Chunk(
            id=payload["chunk_id"],
            text=payload.get("text", ""),
            source=payload["source"],
            tenant_id=payload["tenant_id"],
            groups=payload.get("groups") or ["public"],
            metadata=payload.get("metadata") or {},
            embedding=[float(x) for x in vector] if vector is not None else None,
        )

    # ------------------------------------------------------------------ VectorStore

    def upsert(self, chunks: list[Chunk]) -> int:
        for i in range(0, len(chunks), PAGE_SIZE):
            batch = chunks[i : i + PAGE_SIZE]
            points = []
            for c in batch:
                if c.embedding is None:
                    raise ValueError(f"chunk {c.id} has no embedding")
                points.append(
                    self.m.PointStruct(id=point_id(c.id), vector=c.embedding, payload=self.payload(c))
                )
            self.client.upsert(self.collection, points=points, wait=True)
        return len(chunks)

    def delete(self, *, tenant_id: str, source: str | None = None, chunk_ids: list[str] | None = None) -> int:
        flt = self._scope(tenant_id, source, chunk_ids)
        n = int(self.client.count(self.collection, count_filter=flt, exact=True).count)
        if n:
            self.client.delete(self.collection, points_selector=self.m.FilterSelector(filter=flt), wait=True)
        return n

    def search(self, vector: list[float], k: int, flt: SearchFilter) -> list[ScoredChunk]:
        qf = self.build_filter(flt)
        if hasattr(self.client, "query_points"):
            hits = self.client.query_points(
                self.collection, query=vector, query_filter=qf, limit=k, with_payload=True
            ).points
        else:  # older qdrant-client
            hits = self.client.search(
                self.collection, query_vector=vector, query_filter=qf, limit=k, with_payload=True
            )
        out = []
        for i, h in enumerate(hits):
            chunk = self.to_chunk(h.payload)
            if flt.matches(chunk):  # defence in depth
                out.append(
                    ScoredChunk(chunk=chunk, score=round(float(h.score), 6), retriever="vector", rank=i + 1)
                )
        return out

    def get(self, chunk_ids: list[str], tenant_id: str) -> list[Chunk]:
        if not chunk_ids:
            return []
        recs = self.client.retrieve(self.collection, ids=[point_id(i) for i in chunk_ids], with_payload=True)
        by_id = {
            r.payload["chunk_id"]: self.to_chunk(r.payload)
            for r in recs
            if r.payload.get("tenant_id") == tenant_id
        }
        return [by_id[i] for i in chunk_ids if i in by_id]

    def iter_chunks(self, tenant_id: str | None = None) -> Iterator[Chunk]:
        flt = self._scope(tenant_id) if tenant_id else None
        offset = None
        while True:
            recs, offset = self.client.scroll(
                self.collection,
                scroll_filter=flt,
                limit=PAGE_SIZE,
                offset=offset,
                with_payload=True,
                with_vectors=True,
            )
            for r in recs:
                yield self.to_chunk(r.payload, r.vector)
            if offset is None or not recs:
                return

    def list_sources(self, tenant_id: str, groups: list[str] | None = None) -> list[dict[str, Any]]:
        return summarize_sources(self.iter_chunks(tenant_id), groups)

    def switch_alias(self, alias: str, collection: str | None = None) -> None:
        """Blue-green: point `alias` at `collection` in one atomic operation (see docs/17)."""
        m = self.m
        ops = [
            m.DeleteAliasOperation(delete_alias=m.DeleteAlias(alias_name=alias)),
            m.CreateAliasOperation(
                create_alias=m.CreateAlias(collection_name=collection or self.collection, alias_name=alias)
            ),
        ]
        self.client.update_collection_aliases(change_aliases_operations=ops)

    def health(self) -> dict[str, Any]:
        try:
            n = self.client.count(self.collection, exact=False).count
            return {"ok": True, "backend": self.name, "collection": self.collection, "chunks": int(n)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "backend": self.name, "error": type(exc).__name__}
