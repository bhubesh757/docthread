"""Chroma backend (pip install 'docthread[chroma]').

DOCTHREAD_VECTOR_URL=http://chroma:8000 uses a Chroma server; without it Chroma runs embedded and persists
to <data_dir>/chroma. Chroma metadata values must be scalars, so a chunk's groups are stored as boolean
flags `g::<group>` (for filtering) plus `groups_json` (to rebuild the chunk).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from docthread.core.models import Chunk, ScoredChunk, SearchFilter
from docthread.vectorstores.base import summarize_sources

GROUP_PREFIX = "g::"
PAGE_SIZE = 500


def _and(conds: list[dict[str, Any]]) -> dict[str, Any]:
    return conds[0] if len(conds) == 1 else {"$and": conds}


def _or(conds: list[dict[str, Any]]) -> dict[str, Any]:
    return conds[0] if len(conds) == 1 else {"$or": conds}


def build_where(flt: SearchFilter) -> dict[str, Any]:
    """Translate SearchFilter to a Chroma `where`. Tenant equality is always the first condition."""
    conds: list[dict[str, Any]] = [{"tenant_id": {"$eq": flt.tenant_id}}]
    if "*" not in flt.groups:
        conds.append(
            _or([{GROUP_PREFIX + g: {"$eq": True}} for g in flt.groups] or [{"tenant_id": "__none__"}])
        )
    if flt.sources:
        conds.append({"source": {"$in": list(flt.sources)}})
    if flt.file_types:
        conds.append({"file_type": {"$in": list(flt.file_types)}})
    if flt.page_min is not None:
        conds.append({"page": {"$gte": flt.page_min}})
    if flt.page_max is not None:
        conds.append({"page": {"$lte": flt.page_max}})
    return _and(conds)


def to_metadata(c: Chunk) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "tenant_id": c.tenant_id,
        "source": c.source,
        "groups_json": json.dumps(c.groups),
        "meta_json": json.dumps(c.metadata, default=str),
    }
    if c.metadata.get("file_type") is not None:
        meta["file_type"] = str(c.metadata["file_type"])
    if isinstance(c.metadata.get("page"), int):
        meta["page"] = c.metadata["page"]
    for g in c.groups:
        meta[GROUP_PREFIX + g] = True
    return meta


def from_record(cid: str, text: str | None, meta: dict[str, Any], embedding: Any = None) -> Chunk:
    return Chunk(
        id=cid,
        text=text or "",
        source=meta["source"],
        tenant_id=meta["tenant_id"],
        groups=json.loads(meta.get("groups_json") or '["public"]'),
        metadata=json.loads(meta.get("meta_json") or "{}"),
        embedding=[float(x) for x in embedding] if embedding is not None else None,
    )


class ChromaVectorStore:
    name = "chroma"

    def __init__(self, settings: Any, *, client: Any = None, collection: str | None = None) -> None:
        self.settings = settings
        self.collection_name = collection or settings.collection
        self.client = client or self._make_client(settings)
        self.col = self.client.get_or_create_collection(
            self.collection_name, metadata={"hnsw:space": "cosine"}
        )

    @staticmethod
    def _make_client(settings: Any) -> Any:
        import chromadb  # optional extra

        if settings.vector_url:
            u = urlparse(settings.vector_url)
            return chromadb.HttpClient(
                host=u.hostname or "localhost", port=u.port or 8000, ssl=u.scheme == "https"
            )
        return chromadb.PersistentClient(path=str(Path(settings.data_dir) / "chroma"))

    def upsert(self, chunks: list[Chunk]) -> int:
        for i in range(0, len(chunks), PAGE_SIZE):
            batch = chunks[i : i + PAGE_SIZE]
            if any(c.embedding is None for c in batch):
                raise ValueError("every chunk needs an embedding")
            self.col.upsert(
                ids=[c.id for c in batch],
                embeddings=[c.embedding for c in batch],
                documents=[c.text for c in batch],
                metadatas=[to_metadata(c) for c in batch],
            )
        return len(chunks)

    def _where(self, tenant_id: str, source: str | None) -> dict[str, Any]:
        conds: list[dict[str, Any]] = [{"tenant_id": {"$eq": tenant_id}}]
        if source is not None:
            conds.append({"source": {"$eq": source}})
        return _and(conds)

    def delete(self, *, tenant_id: str, source: str | None = None, chunk_ids: list[str] | None = None) -> int:
        got = self.col.get(where=self._where(tenant_id, source), ids=chunk_ids, include=[])
        ids = list(got.get("ids") or [])
        if ids:
            self.col.delete(ids=ids)
        return len(ids)

    def search(self, vector: list[float], k: int, flt: SearchFilter) -> list[ScoredChunk]:
        res = self.col.query(
            query_embeddings=[vector],
            n_results=max(1, k),
            where=build_where(flt),
            include=["documents", "metadatas", "distances"],
        )
        ids = (res.get("ids") or [[]])[0]
        docs = (res.get("documents") or [[]])[0]
        metas = (res.get("metadatas") or [[]])[0]
        dists = (res.get("distances") or [[]])[0]
        out = []
        for i, (cid, text, meta, dist) in enumerate(zip(ids, docs, metas, dists, strict=False)):
            chunk = from_record(cid, text, meta)
            if not flt.matches(chunk):  # defence in depth: never return another tenant's chunk
                continue
            out.append(
                ScoredChunk(chunk=chunk, score=round(1.0 - float(dist), 6), retriever="vector", rank=i + 1)
            )
        return out

    def get(self, chunk_ids: list[str], tenant_id: str) -> list[Chunk]:
        if not chunk_ids:
            return []
        got = self.col.get(
            ids=chunk_ids, where=self._where(tenant_id, None), include=["documents", "metadatas"]
        )
        by_id = {
            cid: from_record(cid, d, m)
            for cid, d, m in zip(got["ids"], got["documents"], got["metadatas"], strict=False)
        }
        return [by_id[i] for i in chunk_ids if i in by_id]

    def iter_chunks(self, tenant_id: str | None = None) -> Iterator[Chunk]:
        offset = 0
        where = self._where(tenant_id, None) if tenant_id else None
        while True:
            got = self.col.get(
                where=where,
                limit=PAGE_SIZE,
                offset=offset,
                include=["documents", "metadatas", "embeddings"],
            )
            ids = list(got.get("ids") or [])
            if not ids:
                return
            embs = got.get("embeddings")
            embs = list(embs) if embs is not None else [None] * len(ids)
            for cid, d, m, e in zip(ids, got["documents"], got["metadatas"], embs, strict=False):
                yield from_record(cid, d, m, e)
            offset += len(ids)

    def list_sources(self, tenant_id: str, groups: list[str] | None = None) -> list[dict[str, Any]]:
        return summarize_sources(self.iter_chunks(tenant_id), groups)

    def health(self) -> dict[str, Any]:
        try:
            return {
                "ok": True,
                "backend": self.name,
                "collection": self.collection_name,
                "chunks": self.col.count(),
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "backend": self.name, "error": type(exc).__name__}
