"""LangChain retriever backed by DocThread's hybrid search.

``langchain_core`` is imported only when you touch :data:`DocThreadRetriever`, so ``import docthread_sdk`` never
needs LangChain installed::

    from docthread_sdk import Client
    from docthread_sdk.integrations.langchain import DocThreadRetriever

    retriever = DocThreadRetriever(client=Client(api_key="sk_live_..."), top_k=4)
    docs = retriever.invoke("late fee cap")
    print(docs[0].page_content, docs[0].metadata["source"])

Tenant and group filtering still happen on the server, using the client's credentials.
"""

from __future__ import annotations

from typing import Any

from ..models import SearchHit

_CACHE: dict[str, type] = {}


def hit_to_document_fields(hit: SearchHit) -> dict[str, Any]:
    """Map one search hit to ``Document(page_content=..., metadata=...)`` keyword arguments."""
    metadata = dict(hit.metadata)
    metadata.update(
        {
            "source": hit.source,
            "label": hit.label,
            "chunk_id": hit.chunk_id,
            "score": hit.score,
            "retriever": hit.retriever,
        }
    )
    return {"page_content": hit.text, "metadata": metadata}


def _build() -> type:
    try:
        from langchain_core.callbacks import CallbackManagerForRetrieverRun
        from langchain_core.documents import Document
        from langchain_core.retrievers import BaseRetriever
    except ImportError as exc:  # pragma: no cover - exercised only without langchain installed
        raise ImportError("DocThreadRetriever needs LangChain: pip install langchain-core") from exc

    class DocThreadRetriever(BaseRetriever):
        """Retrieve chunks from DocThread (``POST /v1/search``) as LangChain ``Document`` objects."""

        client: Any
        top_k: int = 5
        filters: dict[str, Any] | None = None
        query_transform: str | None = None

        def _get_relevant_documents(
            self, query: str, *, run_manager: CallbackManagerForRetrieverRun
        ) -> list[Document]:
            response = self.client.search(
                query, top_k=self.top_k, filters=self.filters, transform=self.query_transform
            )
            return [Document(**hit_to_document_fields(hit)) for hit in response.results]

    return DocThreadRetriever


def __getattr__(name: str) -> Any:
    if name == "DocThreadRetriever":
        if name not in _CACHE:
            _CACHE[name] = _build()
        return _CACHE[name]
    raise AttributeError(name)


__all__ = ["DocThreadRetriever", "hit_to_document_fields"]  # noqa: F822 - DocThreadRetriever is lazy
