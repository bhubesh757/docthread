"""Contract suite every VectorStore must pass. Add a new backend to `STORES` to run it here."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from vs_fakes import FakeChromaClient, FakeQdrantClient, qmodels

from docthread.config import Settings
from docthread.core.models import Chunk, SearchFilter
from docthread.vectorstores.chroma import ChromaVectorStore
from docthread.vectorstores.memory import MemoryVectorStore
from docthread.vectorstores.qdrant import QdrantVectorStore


def _memory(settings: Settings) -> Any:
    return MemoryVectorStore(None)


def _chroma(settings: Settings) -> Any:
    return ChromaVectorStore(settings, client=FakeChromaClient())


def _qdrant(settings: Settings) -> Any:
    return QdrantVectorStore(settings, client=FakeQdrantClient(), models=qmodels)


STORES: dict[str, Callable[[Settings], Any]] = {
    "memory": _memory,
    "chroma-fake": _chroma,
    "qdrant-fake": _qdrant,
}


def vec(i: int) -> list[float]:
    v = [0.1] * 8
    v[i % 8] = 1.0
    return v


def chunk(
    cid: str,
    tenant: str,
    source: str,
    groups: list[str],
    i: int,
    page: int | None = None,
    file_type: str = "md",
) -> Chunk:
    return Chunk(
        id=cid,
        text=f"text {cid}",
        source=source,
        tenant_id=tenant,
        groups=groups,
        metadata={"file_type": file_type, "page": page, "chunk_index": i, "content_hash": "h"},
        embedding=vec(i),
    )


@pytest.fixture(params=list(STORES))
def store(request: pytest.FixtureRequest, settings: Settings) -> Any:
    s = STORES[request.param](settings)
    s.upsert(
        [
            chunk("c1", "t1", "a.md", ["public"], 0),
            chunk("c2", "t1", "a.md", ["public"], 1),
            chunk("c3", "t1", "crew.pdf", ["field-crew"], 2, page=1, file_type="pdf"),
            chunk("c4", "t1", "crew.pdf", ["field-crew"], 3, page=5, file_type="pdf"),
            chunk("c5", "t2", "a.md", ["public"], 0),
        ]
    )
    return s


def ids(results: list[Any]) -> set[str]:
    return {r.chunk.id for r in results}


def test_search_is_tenant_scoped(store: Any) -> None:
    assert ids(store.search(vec(0), 10, SearchFilter(tenant_id="t2", groups=["*"]))) == {"c5"}
    assert "c5" not in ids(store.search(vec(0), 10, SearchFilter(tenant_id="t1", groups=["*"])))
    assert store.search(vec(0), 10, SearchFilter(tenant_id="nobody", groups=["*"])) == []


def test_search_orders_by_similarity(store: Any) -> None:
    res = store.search(vec(1), 2, SearchFilter(tenant_id="t1", groups=["*"]))
    assert res[0].chunk.id == "c2" and res[0].score > res[1].score and res[0].rank == 1
    assert len(res) == 2 and res[0].retriever == "vector"


def test_group_filter(store: Any) -> None:
    assert ids(store.search(vec(0), 10, SearchFilter(tenant_id="t1", groups=["public"]))) == {"c1", "c2"}
    assert ids(store.search(vec(0), 10, SearchFilter(tenant_id="t1", groups=["field-crew", "x"]))) == {
        "c3",
        "c4",
    }
    assert store.search(vec(0), 10, SearchFilter(tenant_id="t1", groups=["finance"])) == []


def test_source_type_and_page_filters(store: Any) -> None:
    f = SearchFilter(tenant_id="t1", groups=["*"], sources=["crew.pdf"])
    assert ids(store.search(vec(0), 10, f)) == {"c3", "c4"}
    f = SearchFilter(tenant_id="t1", groups=["*"], file_types=["md"])
    assert ids(store.search(vec(0), 10, f)) == {"c1", "c2"}
    f = SearchFilter(tenant_id="t1", groups=["*"], page_min=2, page_max=9)
    assert ids(store.search(vec(0), 10, f)) == {"c4"}


def test_get_respects_tenant(store: Any) -> None:
    assert [c.id for c in store.get(["c2", "c1", "missing"], "t1")] == ["c2", "c1"]
    assert store.get(["c1"], "t2") == []
    assert store.get([], "t1") == []


def test_iter_and_list_sources(store: Any) -> None:
    got = {c.id: c for c in store.iter_chunks("t1")}
    assert set(got) == {"c1", "c2", "c3", "c4"} and got["c3"].groups == ["field-crew"]
    assert got["c3"].metadata["page"] == 1 and got["c1"].embedding is not None
    assert len(list(store.iter_chunks())) == 5
    srcs = store.list_sources("t1", groups=["public"])
    assert [(s["source"], s["chunks"]) for s in srcs] == [("a.md", 2)]


def test_delete_by_source_and_ids(store: Any) -> None:
    assert store.delete(tenant_id="t1", source="a.md") == 2
    assert store.delete(tenant_id="t1", source="a.md") == 0
    assert ids(store.search(vec(0), 10, SearchFilter(tenant_id="t2", groups=["*"]))) == {
        "c5"
    }  # other tenant kept
    assert store.delete(tenant_id="t1", chunk_ids=["c3"]) == 1
    assert {c.id for c in store.iter_chunks("t1")} == {"c4"}
    assert store.delete(tenant_id="t2", chunk_ids=["c4"]) == 0  # cannot delete across tenants


def test_upsert_replaces_and_requires_embedding(store: Any) -> None:
    updated = chunk("c1", "t1", "a.md", ["public"], 0)
    updated.text = "new text"
    store.upsert([updated])
    assert store.get(["c1"], "t1")[0].text == "new text"
    with pytest.raises(ValueError):
        store.upsert([Chunk(id="z", text="z", source="z", tenant_id="t1")])


def test_health(store: Any) -> None:
    h = store.health()
    assert h["ok"] is True and h["chunks"] == 5
