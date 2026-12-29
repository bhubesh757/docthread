"""Backend-specific checks: filter push-down shape, SQL for pgvector, and real-library smoke tests (skipped
when the optional packages are not installed)."""

from __future__ import annotations

from typing import Any

import pytest
from vs_fakes import FakeChromaClient, FakeQdrantClient, qmodels

from docthread.config import Settings
from docthread.core.models import Chunk, SearchFilter
from docthread.vectorstores import pgvector
from docthread.vectorstores.chroma import GROUP_PREFIX, ChromaVectorStore, build_where, to_metadata
from docthread.vectorstores.qdrant import QdrantVectorStore, point_id


def test_chroma_where_shapes() -> None:
    assert build_where(SearchFilter(tenant_id="t1", groups=["*"])) == {"tenant_id": {"$eq": "t1"}}
    w = build_where(SearchFilter(tenant_id="t1", groups=["public"], sources=["a"], page_min=2))
    assert w == {
        "$and": [
            {"tenant_id": {"$eq": "t1"}},
            {GROUP_PREFIX + "public": {"$eq": True}},
            {"source": {"$in": ["a"]}},
            {"page": {"$gte": 2}},
        ]
    }
    w = build_where(SearchFilter(tenant_id="t1", groups=["a", "b"]))
    assert w["$and"][1] == {"$or": [{GROUP_PREFIX + "a": {"$eq": True}}, {GROUP_PREFIX + "b": {"$eq": True}}]}


def test_chroma_metadata_is_scalar() -> None:
    c = Chunk(
        id="x", text="t", source="s", tenant_id="t1", groups=["a", "b"], metadata={"page": None, "k": [1]}
    )
    meta = to_metadata(c)
    assert "page" not in meta and meta[GROUP_PREFIX + "a"] is True
    assert all(isinstance(v, str | int | float | bool) for v in meta.values())


def test_chroma_search_pushes_filter(settings: Settings) -> None:
    client = FakeChromaClient()
    store = ChromaVectorStore(settings, client=client)
    store.search([0.1] * 8, 3, SearchFilter(tenant_id="t9", groups=["public"]))
    where = client.collections["unit"].queries[-1]["where"]
    assert where["$and"][0] == {"tenant_id": {"$eq": "t9"}}


def test_qdrant_filter_and_indexes(settings: Settings) -> None:
    client = FakeQdrantClient()
    store = QdrantVectorStore(settings, client=client, models=qmodels)
    assert {"tenant_id", "groups", "source", "page"} <= set(client.indexes)
    f = store.build_filter(SearchFilter(tenant_id="t1", groups=["public"], file_types=["pdf"], page_max=3))
    keys = [c.key for c in f.must]
    assert keys == ["tenant_id", "groups", "file_type", "page"] and f.must[0].match.value == "t1"
    assert [c.key for c in store.build_filter(SearchFilter(tenant_id="t1", groups=["*"])).must] == [
        "tenant_id"
    ]
    assert point_id("c_1") == point_id("c_1") != point_id("c_2")


def test_qdrant_switch_alias(settings: Settings) -> None:
    client = FakeQdrantClient()
    store = QdrantVectorStore(settings, client=client, models=qmodels, collection="unit_v2")
    store.switch_alias("unit")
    assert client.aliases == {"unit": "unit_v2"}


# --------------------------------------------------------------------------- pgvector


class FakeCursor:
    def __init__(self, rows: list[tuple] | None = None, rowcount: int = 0) -> None:
        self.rows, self.rowcount = rows or [], rowcount

    def fetchall(self) -> list[tuple]:
        return self.rows

    def fetchone(self) -> tuple:
        return self.rows[0] if self.rows else (0,)


class FakeConn:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.next_rows: list[tuple] = []

    def execute(self, sql: str, params: Any = ()) -> FakeCursor:
        self.calls.append((sql, params))
        rows, self.next_rows = self.next_rows, []
        return FakeCursor(rows, rowcount=3 if sql.startswith("DELETE") else 0)


def test_pgvector_where() -> None:
    sql, params = pgvector.build_where(
        SearchFilter(
            tenant_id="t1",
            groups=["public", "crew"],
            sources=["a"],
            file_types=["pdf"],
            page_min=1,
            page_max=4,
        )
    )
    assert sql.startswith("tenant_id = %s") and "groups && %s::text[]" in sql
    assert params == ["t1", ["public", "crew"], ["a"], ["pdf"], 1, 4]
    sql, params = pgvector.build_where(SearchFilter(tenant_id="t1", groups=["*"]))
    assert sql == "tenant_id = %s" and params == ["t1"]


def test_pgvector_schema_and_queries(settings: Settings) -> None:
    conn = FakeConn()
    store = pgvector.PgVectorStore(settings, conn=conn)
    ddl = " ".join(sql for sql, _ in conn.calls)
    assert "CREATE EXTENSION IF NOT EXISTS vector" in ddl and "vector(8)" in ddl
    assert "USING hnsw (embedding vector_cosine_ops)" in ddl and store.table == "docthread_chunks_unit"

    store.upsert(
        [
            Chunk(
                id="c1",
                text="t",
                source="s",
                tenant_id="t1",
                metadata={"page": 2, "file_type": "pdf"},
                embedding=[0.5] * 8,
            )
        ]
    )
    sql, params = conn.calls[-1]
    assert sql.startswith("INSERT INTO docthread_chunks_unit") and params[0] == "c1" and params[5] == 2

    conn.next_rows = [("c1", "t1", "s", ["public"], "t", {"page": 2}, None, 0.91)]
    res = store.search([0.5] * 8, 3, SearchFilter(tenant_id="t1", groups=["public"]))
    sql, params = conn.calls[-1]
    assert "WHERE tenant_id = %s AND groups && %s::text[]" in sql and params[1] == "t1"
    assert res[0].chunk.id == "c1" and res[0].score == 0.91

    conn.next_rows = [("c9", "t2", "s", ["public"], "t", {}, None, 0.5)]  # a wrong-tenant row is dropped
    assert store.search([0.5] * 8, 3, SearchFilter(tenant_id="t1", groups=["*"])) == []

    assert store.delete(tenant_id="t1", source="s") == 3
    assert conn.calls[-1][1] == ["t1", "s"]

    conn.next_rows = [("c1", "t1", "s", ["public"], "t", '{"page": 2}', "[0.5,0.5]")]
    assert store.get(["c1"], "t1")[0].embedding == [0.5, 0.5]


def test_pgvector_requires_postgres_url(settings: Settings) -> None:
    pytest.importorskip("psycopg")
    with pytest.raises(ValueError):
        pgvector.PgVectorStore._connect(settings)


# --------------------------------------------------------------------------- real libraries (optional)


def test_real_chroma_roundtrip(settings: Settings) -> None:
    pytest.importorskip("chromadb")
    store = ChromaVectorStore(settings)
    store.upsert([Chunk(id="c1", text="t", source="s", tenant_id="t1", embedding=[0.1] * 8)])
    assert store.search([0.1] * 8, 1, SearchFilter(tenant_id="t1", groups=["public"]))[0].chunk.id == "c1"


def test_real_qdrant_roundtrip(settings: Settings) -> None:
    pytest.importorskip("qdrant_client")
    store = QdrantVectorStore(settings)
    store.upsert([Chunk(id="c1", text="t", source="s", tenant_id="t1", embedding=[0.1] * 8)])
    assert store.search([0.1] * 8, 1, SearchFilter(tenant_id="t1", groups=["public"]))[0].chunk.id == "c1"
    assert store.search([0.1] * 8, 1, SearchFilter(tenant_id="t2", groups=["*"])) == []
