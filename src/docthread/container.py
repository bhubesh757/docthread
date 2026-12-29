"""Builds every component once from Settings. The API, MCP server, workers and CLI all share it."""

from __future__ import annotations

from functools import cached_property
from pathlib import Path
from typing import Any, cast

from docthread.config import Settings, get_settings
from docthread.core.db import Database
from docthread.core.models import SearchFilter
from docthread.prompts.registry import PromptRegistry
from docthread.providers.embeddings import Embedder, build_embedder
from docthread.providers.llm import ResilientLLM
from docthread.retrieval.bm25 import BM25Index
from docthread.vectorstores.base import VectorStore


def build_vector_store(settings: Settings) -> VectorStore:
    if settings.vector_store == "memory":
        from docthread.vectorstores.memory import MemoryVectorStore

        path = None if settings.env == "test" else str(Path(settings.data_dir) / "vectors.json")
        return MemoryVectorStore(path)
    if settings.vector_store == "chroma":
        from docthread.vectorstores.chroma import ChromaVectorStore

        return ChromaVectorStore(settings)
    if settings.vector_store == "qdrant":
        from docthread.vectorstores.qdrant import QdrantVectorStore

        return QdrantVectorStore(settings)
    from docthread.vectorstores.pgvector import PgVectorStore

    return PgVectorStore(settings)


class DocThread:
    """Service container. Attributes are created on first use, so tests only pay for what they touch."""

    def __init__(self, settings: Settings | None = None, **overrides: Any) -> None:
        self.settings = settings or get_settings()
        for k, v in overrides.items():  # tests inject fakes: DocThread(settings, llm=FakeLLM(...))
            setattr(self, k, v)

    # ---- providers
    @cached_property
    def llm(self) -> ResilientLLM:
        from docthread.providers.llm_settings import SwitchableLLM

        return cast(ResilientLLM, SwitchableLLM(self))

    @cached_property
    def embedder(self) -> Embedder:
        return build_embedder(self.settings)

    @cached_property
    def prompts(self) -> PromptRegistry:
        return PromptRegistry()

    # ---- storage
    @cached_property
    def db(self) -> Database:
        url = self.settings.database_url
        if self.settings.env == "test" and url.startswith("sqlite:///./"):
            url = "sqlite:///:memory:"
        return Database(url)

    @cached_property
    def store(self) -> VectorStore:
        return build_vector_store(self.settings)

    @cached_property
    def bm25(self) -> BM25Index:
        idx = BM25Index()
        idx.add(list(self.store.iter_chunks()))
        return idx

    # ---- pipeline parts (implemented in their own packages)
    @cached_property
    def ingestor(self) -> Any:
        from docthread.ingestion.pipeline import Ingestor

        return Ingestor(self)

    @cached_property
    def retriever(self) -> Any:
        from docthread.retrieval.hybrid import HybridRetriever

        return HybridRetriever(self)

    @cached_property
    def answerer(self) -> Any:
        from docthread.generation.answerer import Answerer

        return Answerer(self.llm, self.prompts)

    @cached_property
    def sessions(self) -> Any:
        from docthread.memory.store import build_session_store

        return build_session_store(self)

    @cached_property
    def memory(self) -> Any:
        from docthread.memory.conversation import ConversationMemory

        return ConversationMemory(self)

    @cached_property
    def pipeline(self) -> Any:
        from docthread.agents.graph import AskPipeline

        return AskPipeline(self)

    @cached_property
    def sql_tool(self) -> Any:
        from docthread.agents.sql import SQLTool

        return SQLTool(self)

    @cached_property
    def web_search(self) -> Any:
        from docthread.agents.web import build_web_search

        return build_web_search(self.settings)

    # ---- platform
    @cached_property
    def guards(self) -> Any:
        if not self.settings.guardrails_enabled:
            from docthread.core.contracts import NullGuardrails

            return NullGuardrails()
        if self.settings.guard_backend == "nemo":
            from docthread.guardrails.nemo import NemoGuardrails

            return NemoGuardrails(self)
        from docthread.guardrails.engine import Guardrails

        return Guardrails(self)

    @cached_property
    def cache(self) -> Any:
        if not self.settings.cache_enabled:
            from docthread.core.contracts import NullCache

            return NullCache()
        from docthread.performance.cache import AnswerCache

        return AnswerCache(self)

    @cached_property
    def budgets(self) -> Any:
        from docthread.performance.budget import BudgetManager

        return BudgetManager(self)

    @cached_property
    def rate_limiter(self) -> Any:
        from docthread.performance.ratelimit import RateLimiter

        return RateLimiter(self)

    @cached_property
    def auth(self) -> Any:
        from docthread.auth.service import AuthService

        return AuthService(self)

    @cached_property
    def jobs(self) -> Any:
        from docthread.workers.queue import JobQueue

        return JobQueue(self)

    @cached_property
    def feedback(self) -> Any:
        from docthread.observability.feedback import FeedbackStore

        return FeedbackStore(self)

    # ---- convenience
    def search_filter(self, principal: Any, **kw: Any) -> SearchFilter:
        groups = principal.visible_groups() if principal.role not in ("owner", "admin") else ["*"]
        return SearchFilter(tenant_id=principal.tenant_id, groups=groups, **kw)


_default: DocThread | None = None


def get_container() -> DocThread:
    global _default
    if _default is None:
        _default = DocThread()
    return _default


def set_container(c: DocThread | None) -> None:
    global _default
    _default = c
