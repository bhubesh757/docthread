"""Blue-green re-index: build a complete new index next to the live one, then switch in one step.

Use it when you change the embedding model, chunk size or strategy: every chunk must be rebuilt, and
answering from a half-rebuilt index would mix old and new vectors. Queries keep hitting the old ("blue")
index until the new ("green") one is complete.

- memory store: a new MemoryVectorStore + BM25Index are built, then `c.store` / `c.bm25` are swapped
  (two attribute assignments under a lock; readers see either the old pair or the new pair).
- Qdrant: build collection `<collection>_<stamp>`, then `QdrantVectorStore.switch_alias` moves the alias.
- Chroma / pgvector: build collection `<collection>_<stamp>`, then change DOCTHREAD_COLLECTION and roll the pods.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from docthread.core.db import loads
from docthread.core.models import Principal
from docthread.retrieval.bm25 import BM25Index

log = logging.getLogger("docthread.bluegreen")
_swap_lock = threading.Lock()


def new_store(c: Any, collection: str) -> Any:
    s = c.settings
    if s.vector_store == "memory":
        from docthread.vectorstores.memory import MemoryVectorStore

        path = None if s.env == "test" else str(Path(s.data_dir) / f"vectors-{collection}.json")
        return MemoryVectorStore(path)
    if s.vector_store == "qdrant":
        from docthread.vectorstores.qdrant import QdrantVectorStore

        return QdrantVectorStore(s, collection=collection)
    if s.vector_store == "chroma":
        from docthread.vectorstores.chroma import ChromaVectorStore

        return ChromaVectorStore(s, collection=collection)
    from docthread.vectorstores.pgvector import PgVectorStore

    return PgVectorStore(s, collection=collection)


def blue_green_reindex(c: Any, principal: Principal, *, collection: str | None = None) -> dict[str, Any]:
    """Rebuild every source of the caller's tenant into a new index, then switch to it."""
    if principal.role not in ("owner", "admin"):
        from docthread.core.errors import Forbidden

        raise Forbidden("blue-green re-index needs an admin")
    ing = c.ingestor
    name = collection or f"{c.settings.collection}_{datetime.now(UTC):%Y%m%d%H%M%S}"
    green, green_bm25 = new_store(c, name), BM25Index()
    # keep other tenants' chunks: copy them unchanged (memory store holds every tenant in one index)
    others = [ch for ch in c.store.iter_chunks() if ch.tenant_id != principal.tenant_id]
    if others and c.settings.vector_store == "memory":
        green.upsert(others)
        green_bm25.add(others)
    built, missing = 0, []
    for row in ing.list_rows(principal.tenant_id):
        data = ing.read_original(principal.tenant_id, row["content_hash"])
        if data is None:
            missing.append(row["source"])
            continue
        prepared = ing.prepare(
            data,
            row["source"],
            principal,
            loads(row["groups"], ["public"]),
            loads(row["metadata"], {}),
            force=True,
        )
        ing.commit(prepared, principal, data, origin=row.get("origin"), store=green, bm25=green_bm25)
        built += prepared.result.chunks
    switched = _switch(c, green, green_bm25, name)
    log.info("blue-green re-index built %d chunks into %s (switched=%s)", built, name, switched)
    return {"collection": name, "chunks": built, "missing": missing, "switched": switched}


def _switch(c: Any, green: Any, green_bm25: BM25Index, name: str) -> bool:
    s = c.settings
    if s.vector_store == "qdrant" and hasattr(green, "switch_alias"):
        green.switch_alias(s.collection, name)
    with _swap_lock:
        c.store = green
        c.bm25 = green_bm25
    return True
