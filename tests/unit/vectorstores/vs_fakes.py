"""Test doubles that behave like the Chroma and Qdrant clients closely enough to run the store contract suite
offline. They evaluate filters themselves, so a store that forgets to push a filter down fails the tests."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any


def _cos(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


# --------------------------------------------------------------------------- chroma


def chroma_match(meta: dict[str, Any], where: dict[str, Any] | None) -> bool:
    if not where:
        return True
    if "$and" in where:
        assert len(where["$and"]) >= 2, "chroma requires 2+ operands for $and"
        return all(chroma_match(meta, w) for w in where["$and"])
    if "$or" in where:
        assert len(where["$or"]) >= 2, "chroma requires 2+ operands for $or"
        return any(chroma_match(meta, w) for w in where["$or"])
    assert len(where) == 1, "chroma requires one key per where clause"
    key, cond = next(iter(where.items()))
    val = meta.get(key)
    if not isinstance(cond, dict):
        return val == cond
    op, arg = next(iter(cond.items()))
    if op == "$eq":
        return val == arg
    if op == "$in":
        return val in arg
    if val is None:
        return False
    return {"$gte": val >= arg, "$lte": val <= arg, "$gt": val > arg, "$lt": val < arg}[op]


class FakeChromaCollection:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.queries: list[dict[str, Any]] = []

    def upsert(
        self, ids: list[str], embeddings: list[Any], documents: list[str], metadatas: list[dict]
    ) -> None:
        for i, e, d, m in zip(ids, embeddings, documents, metadatas, strict=True):
            assert all(isinstance(v, str | int | float | bool) for v in m.values()), (
                "chroma metadata must be scalar"
            )
            self.rows[i] = {"embedding": list(e), "document": d, "metadata": dict(m)}

    def _select(self, ids: list[str] | None, where: dict[str, Any] | None) -> list[str]:
        return [
            i
            for i, r in self.rows.items()
            if (ids is None or i in ids) and chroma_match(r["metadata"], where)
        ]

    def get(
        self,
        ids: list[str] | None = None,
        where: dict | None = None,
        include: list[str] | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> dict[str, Any]:
        sel = self._select(ids, where)[offset : offset + limit if limit else None]
        return {
            "ids": sel,
            "documents": [self.rows[i]["document"] for i in sel],
            "metadatas": [self.rows[i]["metadata"] for i in sel],
            "embeddings": [self.rows[i]["embedding"] for i in sel],
        }

    def query(
        self,
        query_embeddings: list[list[float]],
        n_results: int,
        where: dict | None = None,
        include: list[str] | None = None,
    ) -> dict[str, Any]:
        self.queries.append({"where": where})
        q = query_embeddings[0]
        sel = sorted(self._select(None, where), key=lambda i: -_cos(q, self.rows[i]["embedding"]))[:n_results]
        return {
            "ids": [sel],
            "documents": [[self.rows[i]["document"] for i in sel]],
            "metadatas": [[self.rows[i]["metadata"] for i in sel]],
            "distances": [[1 - _cos(q, self.rows[i]["embedding"]) for i in sel]],
        }

    def delete(self, ids: list[str]) -> None:
        for i in ids:
            self.rows.pop(i, None)

    def count(self) -> int:
        return len(self.rows)


class FakeChromaClient:
    def __init__(self) -> None:
        self.collections: dict[str, FakeChromaCollection] = {}

    def get_or_create_collection(self, name: str, metadata: dict | None = None) -> FakeChromaCollection:
        return self.collections.setdefault(name, FakeChromaCollection())


# --------------------------------------------------------------------------- qdrant


@dataclass
class _Obj:
    kw: dict[str, Any] = field(default_factory=dict)

    def __getattr__(self, item: str) -> Any:
        try:
            return self.kw[item]
        except KeyError as exc:
            raise AttributeError(item) from exc


def _factory(name: str) -> Any:
    def make(*args: Any, **kw: Any) -> Any:
        o = _Obj(dict(kw))
        o.kw["_type"] = name
        if args:
            o.kw["_args"] = args
        return o

    return make


qmodels = SimpleNamespace(
    **{
        n: _factory(n)
        for n in (
            "Filter",
            "FieldCondition",
            "MatchValue",
            "MatchAny",
            "Range",
            "PointStruct",
            "VectorParams",
            "FilterSelector",
            "DeleteAliasOperation",
            "DeleteAlias",
            "CreateAliasOperation",
            "CreateAlias",
        )
    },
    Distance=SimpleNamespace(COSINE="Cosine"),
    PayloadSchemaType=SimpleNamespace(KEYWORD="keyword", INTEGER="integer"),
)


def q_match(payload: dict[str, Any], flt: Any) -> bool:
    if flt is None:
        return True
    for cond in flt.must:
        val = payload.get(cond.key)
        if cond.kw.get("match") is not None:
            m = cond.match
            if m._type == "MatchValue":
                ok = val == m.value or (isinstance(val, list) and m.value in val)
            else:
                ok = bool(set(val) & set(m.any)) if isinstance(val, list) else val in m.any
            if not ok:
                return False
        if cond.kw.get("range") is not None:
            r = cond.range
            if val is None or (r.gte is not None and val < r.gte) or (r.lte is not None and val > r.lte):
                return False
    return True


class FakeQdrantClient:
    def __init__(self) -> None:
        self.points: dict[str, dict[str, dict[str, Any]]] = {}
        self.indexes: list[str] = []
        self.aliases: dict[str, str] = {}
        self.filters: list[Any] = []

    def collection_exists(self, name: str) -> bool:
        return name in self.points

    def create_collection(self, name: str, vectors_config: Any) -> None:
        self.points[name] = {}

    def create_payload_index(self, name: str, field_name: str, field_schema: Any) -> None:
        self.indexes.append(field_name)

    def upsert(self, name: str, points: list[Any], wait: bool = True) -> None:
        for p in points:
            self.points[name][p.id] = {"vector": list(p.vector), "payload": dict(p.payload)}

    def count(self, name: str, count_filter: Any = None, exact: bool = True) -> Any:
        n = sum(q_match(p["payload"], count_filter) for p in self.points[name].values())
        return SimpleNamespace(count=n)

    def delete(self, name: str, points_selector: Any, wait: bool = True) -> None:
        flt = points_selector.filter
        for pid in [k for k, p in self.points[name].items() if q_match(p["payload"], flt)]:
            del self.points[name][pid]

    def query_points(
        self, name: str, query: list[float], query_filter: Any, limit: int, with_payload: bool
    ) -> Any:
        self.filters.append(query_filter)
        hits = [
            SimpleNamespace(payload=p["payload"], score=_cos(query, p["vector"]))
            for p in self.points[name].values()
            if q_match(p["payload"], query_filter)
        ]
        hits.sort(key=lambda h: -h.score)
        return SimpleNamespace(points=hits[:limit])

    def retrieve(self, name: str, ids: list[str], with_payload: bool) -> list[Any]:
        return [
            SimpleNamespace(payload=self.points[name][i]["payload"]) for i in ids if i in self.points[name]
        ]

    def scroll(
        self, name: str, scroll_filter: Any, limit: int, offset: Any, with_payload: bool, with_vectors: bool
    ) -> tuple[list[Any], Any]:
        items = [(k, p) for k, p in sorted(self.points[name].items()) if q_match(p["payload"], scroll_filter)]
        start = offset or 0
        page = items[start : start + limit]
        nxt = start + limit if start + limit < len(items) else None
        return [SimpleNamespace(payload=p["payload"], vector=p["vector"]) for _, p in page], nxt

    def update_collection_aliases(self, change_aliases_operations: list[Any]) -> None:
        for op in change_aliases_operations:
            if op._type == "CreateAliasOperation":
                self.aliases[op.create_alias.alias_name] = op.create_alias.collection_name
