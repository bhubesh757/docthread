"""PostgreSQL + pgvector backend (pip install 'docthread[pgvector]').

Uses DOCTHREAD_VECTOR_URL, or DOCTHREAD_DATABASE_URL when that is Postgres. One table per collection
(`docthread_chunks_<collection>`), an HNSW index on the embedding (cosine) and a btree index on tenant_id.
Every query has `tenant_id = %s` in its WHERE clause; groups use the array overlap operator `&&`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

from docthread.core.models import Chunk, ScoredChunk, SearchFilter
from docthread.vectorstores.base import summarize_sources

COLUMNS = "id, tenant_id, source, groups, text, metadata, embedding"


def table_name(collection: str) -> str:
    return "docthread_chunks_" + (re.sub(r"[^a-z0-9_]", "_", collection.lower()) or "default")[:40]


def build_where(flt: SearchFilter) -> tuple[str, list[Any]]:
    """SQL WHERE clause and its parameters. The tenant condition is always first."""
    sql, params = ["tenant_id = %s"], [flt.tenant_id]
    if "*" not in flt.groups:
        sql.append("groups && %s::text[]")
        params.append(list(flt.groups))
    if flt.sources:
        sql.append("source = ANY(%s::text[])")
        params.append(list(flt.sources))
    if flt.file_types:
        sql.append("file_type = ANY(%s::text[])")
        params.append(list(flt.file_types))
    if flt.page_min is not None:
        sql.append("page >= %s")
        params.append(flt.page_min)
    if flt.page_max is not None:
        sql.append("page <= %s")
        params.append(flt.page_max)
    return " AND ".join(sql), params


def _vec(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.7g}" for x in v) + "]"


def _parse_vec(v: Any) -> list[float] | None:
    if v is None:
        return None
    if isinstance(v, str):
        return [float(x) for x in v.strip("[]").split(",") if x]
    return [float(x) for x in v]


class PgVectorStore:
    name = "pgvector"

    def __init__(self, settings: Any, *, conn: Any = None, collection: str | None = None) -> None:
        self.settings = settings
        self.table = table_name(collection or settings.collection)
        self.dim = int(getattr(settings, "embedding_dim", 384))
        self.conn = conn or self._connect(settings)
        self._ensure_schema()

    @staticmethod
    def _connect(settings: Any) -> Any:
        import psycopg  # optional extra

        url = settings.vector_url or settings.database_url
        if not url.startswith(("postgres://", "postgresql://")):
            raise ValueError(
                "pgvector needs DOCTHREAD_VECTOR_URL (or DOCTHREAD_DATABASE_URL) to be a postgresql:// URL"
            )
        return psycopg.connect(url, autocommit=True)

    def _exec(self, sql: str, params: Any = ()) -> Any:
        return self.conn.execute(sql, params)

    def _ensure_schema(self) -> None:
        t = self.table
        for stmt in (
            "CREATE EXTENSION IF NOT EXISTS vector",
            f"CREATE TABLE IF NOT EXISTS {t} (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL,"
            " source TEXT NOT NULL, groups TEXT[] NOT NULL, file_type TEXT, page INTEGER,"
            " text TEXT NOT NULL, metadata JSONB NOT NULL,"
            f" embedding vector({self.dim}) NOT NULL)",
            f"CREATE INDEX IF NOT EXISTS {t}_tenant_idx ON {t} (tenant_id, source)",
            f"CREATE INDEX IF NOT EXISTS {t}_groups_idx ON {t} USING gin (groups)",
            f"CREATE INDEX IF NOT EXISTS {t}_hnsw_idx ON {t} USING hnsw (embedding vector_cosine_ops)",
        ):
            self._exec(stmt)

    def _row_to_chunk(self, row: Any, with_vec: bool = True) -> Chunk:
        cid, tenant, source, groups, text, meta, emb = row[:7]
        if isinstance(meta, str):
            meta = json.loads(meta)
        return Chunk(
            id=cid,
            text=text,
            source=source,
            tenant_id=tenant,
            groups=list(groups or ["public"]),
            metadata=meta or {},
            embedding=_parse_vec(emb) if with_vec else None,
        )

    def upsert(self, chunks: list[Chunk]) -> int:
        sql = (
            f"INSERT INTO {self.table} (id, tenant_id, source, groups, file_type, page, text, metadata,"
            " embedding)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::vector) ON CONFLICT (id) DO UPDATE SET"
            " tenant_id = EXCLUDED.tenant_id, source = EXCLUDED.source, groups = EXCLUDED.groups,"
            " file_type = EXCLUDED.file_type, page = EXCLUDED.page, text = EXCLUDED.text,"
            " metadata = EXCLUDED.metadata, embedding = EXCLUDED.embedding"
        )
        for c in chunks:
            if c.embedding is None:
                raise ValueError(f"chunk {c.id} has no embedding")
            page = c.metadata.get("page")
            self._exec(
                sql,
                (
                    c.id,
                    c.tenant_id,
                    c.source,
                    list(c.groups),
                    c.metadata.get("file_type"),
                    page if isinstance(page, int) else None,
                    c.text,
                    json.dumps(c.metadata, default=str),
                    _vec(c.embedding),
                ),
            )
        return len(chunks)

    def delete(self, *, tenant_id: str, source: str | None = None, chunk_ids: list[str] | None = None) -> int:
        sql, params = f"DELETE FROM {self.table} WHERE tenant_id = %s", [tenant_id]
        if source is not None:
            sql += " AND source = %s"
            params.append(source)
        if chunk_ids is not None:
            sql += " AND id = ANY(%s::text[])"
            params.append(list(chunk_ids))
        cur = self._exec(sql, params)
        return int(getattr(cur, "rowcount", 0) or 0)

    def search(self, vector: list[float], k: int, flt: SearchFilter) -> list[ScoredChunk]:
        where, params = build_where(flt)
        q = _vec(vector)
        sql = (
            f"SELECT {COLUMNS}, 1 - (embedding <=> %s::vector) AS score FROM {self.table} WHERE {where}"
            " ORDER BY embedding <=> %s::vector LIMIT %s"
        )
        rows = self._exec(sql, [q, *params, q, k]).fetchall()
        out = []
        for i, row in enumerate(rows):
            chunk = self._row_to_chunk(row, with_vec=False)
            if flt.matches(chunk):
                out.append(
                    ScoredChunk(chunk=chunk, score=round(float(row[7]), 6), retriever="vector", rank=i + 1)
                )
        return out

    def get(self, chunk_ids: list[str], tenant_id: str) -> list[Chunk]:
        if not chunk_ids:
            return []
        rows = self._exec(
            f"SELECT {COLUMNS} FROM {self.table} WHERE tenant_id = %s AND id = ANY(%s::text[])",
            [tenant_id, list(chunk_ids)],
        ).fetchall()
        by_id = {r[0]: self._row_to_chunk(r) for r in rows}
        return [by_id[i] for i in chunk_ids if i in by_id]

    def iter_chunks(self, tenant_id: str | None = None) -> Iterator[Chunk]:
        last = ""
        while True:
            if tenant_id:
                sql = (
                    f"SELECT {COLUMNS} FROM {self.table}"
                    " WHERE tenant_id = %s AND id > %s ORDER BY id LIMIT 500"
                )
                params: list[Any] = [tenant_id, last]
            else:
                sql = f"SELECT {COLUMNS} FROM {self.table} WHERE id > %s ORDER BY id LIMIT 500"
                params = [last]
            rows = self._exec(sql, params).fetchall()
            if not rows:
                return
            for r in rows:
                yield self._row_to_chunk(r)
            last = rows[-1][0]

    def list_sources(self, tenant_id: str, groups: list[str] | None = None) -> list[dict[str, Any]]:
        return summarize_sources(self.iter_chunks(tenant_id), groups)

    def health(self) -> dict[str, Any]:
        try:
            n = self._exec(f"SELECT COUNT(*) FROM {self.table}").fetchone()[0]
            return {"ok": True, "backend": self.name, "table": self.table, "chunks": int(n)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "backend": self.name, "error": type(exc).__name__}
