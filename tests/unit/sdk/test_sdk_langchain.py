"""LangChain adapter: lazy import and Document mapping."""

from __future__ import annotations

import importlib
import sys

import pytest

from docthread_sdk.integrations import langchain as lc
from docthread_sdk.models import SearchHit, SearchResponse


def test_import_does_not_load_langchain() -> None:
    sys.modules.pop("docthread_sdk.integrations.langchain", None)
    before = {m for m in sys.modules if m.startswith("langchain_core")}
    importlib.import_module("docthread_sdk.integrations.langchain")
    importlib.import_module("docthread_sdk")
    after = {m for m in sys.modules if m.startswith("langchain_core")}
    assert after == before


def test_hit_to_document_fields() -> None:
    hit = SearchHit(
        chunk_id="c_1",
        source="a.md",
        label="a.md · Intro",
        text="hello",
        score=0.5,
        retriever="hybrid",
        metadata={"page": 2},
    )
    fields = lc.hit_to_document_fields(hit)
    assert fields["page_content"] == "hello"
    assert fields["metadata"] == {
        "page": 2,
        "source": "a.md",
        "label": "a.md · Intro",
        "chunk_id": "c_1",
        "score": 0.5,
        "retriever": "hybrid",
    }


def test_retriever_returns_documents() -> None:
    pytest.importorskip("langchain_core")

    class StubClient:
        def __init__(self) -> None:
            self.calls: list[tuple] = []

        def search(self, query, top_k=5, filters=None, transform=None):
            self.calls.append((query, top_k, filters, transform))
            return SearchResponse(
                results=[SearchHit(source="billing-policy.md", text="Late fee is 2%", score=0.9)]
            )

    from docthread_sdk.integrations.langchain import DocThreadRetriever

    stub = StubClient()
    retriever = DocThreadRetriever(client=stub, top_k=3, filters={"sources": ["billing-policy.md"]})
    docs = retriever.invoke("late fee")
    assert docs[0].page_content == "Late fee is 2%" and docs[0].metadata["source"] == "billing-policy.md"
    assert stub.calls == [("late fee", 3, {"sources": ["billing-policy.md"]}, None)]


def test_unknown_attribute() -> None:
    with pytest.raises(AttributeError):
        lc.NotAThing  # noqa: B018
