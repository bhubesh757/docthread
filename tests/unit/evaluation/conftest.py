"""Fakes for evaluation tests: a tiny container with a real FakeLLM, prompts, memory store and Answerer,
plus simple fake ingestor/retriever/pipeline so run_eval works before the real ones exist."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from docthread.core.models import Chunk, Principal, ScoredChunk, SearchFilter, sha256
from docthread.core.text import overlap_ratio
from docthread.generation.answerer import Answerer, GenerationInput
from docthread.prompts.registry import PromptRegistry
from docthread.providers.llm import FakeLLM
from docthread.vectorstores.memory import MemoryVectorStore


class FakeIngestor:
    def __init__(self, c: Any) -> None:
        self.c = c
        self.calls: list[tuple[str, list[str]]] = []

    def ingest_path(self, path: str, principal: Principal, groups: list[str] | None = None) -> list[dict]:
        p = Path(path)
        groups = groups or ["public"]
        self.calls.append((p.name, groups))
        sections = re.split(r"\n(?=## )", p.read_text())
        chunks = []
        for i, text in enumerate(sections):
            cid = "c_" + sha256(f"{principal.tenant_id}|{p.name}|{i}|{text}")[:12]
            section = text.splitlines()[0].lstrip("# ").strip()
            chunks.append(Chunk(id=cid, text=text, source=p.name, tenant_id=principal.tenant_id,
                                groups=groups,
                                metadata={"section": section, "chunk_index": i}, embedding=[1.0]))
        self.c.store.upsert(chunks)
        return [{"source": p.name, "chunks": len(chunks)}]


@dataclass
class Result:
    chunks: list[ScoredChunk]
    queries: list[str] = field(default_factory=list)


class FakeRetriever:
    def __init__(self, c: Any) -> None:
        self.c = c

    def retrieve(self, query: str, flt: SearchFilter, k: int | None = None, **_: Any) -> Result:
        scored = [ScoredChunk(chunk=ch, score=overlap_ratio(query, ch.text))
                  for ch in self.c.store.iter_chunks(flt.tenant_id) if flt.matches(ch)]
        scored = [s for s in sorted(scored, key=lambda s: -s.score) if s.score > 0]
        return Result(scored[: k or 5], [query])


class FakePipeline:
    def __init__(self, c: Any) -> None:
        self.c = c
        self.answerer = Answerer(c.llm, c.prompts)

    def ask(self, question: str, principal: Principal, session_id: str | None = None,
            options: dict | None = None):
        flt = self.c.search_filter(principal)
        chunks = self.c.retriever.retrieve(question, flt, k=(options or {}).get("top_k", 5)).chunks
        chunks = [c for c in chunks if c.score >= 0.25]
        return self.answerer.generate(GenerationInput(question=question, chunks=chunks))


class FakeContainer:
    def __init__(self, data_dir: Path) -> None:
        self.settings = SimpleNamespace(data_dir=str(data_dir), mode="mock")
        self.llm = FakeLLM()
        self.prompts = PromptRegistry()
        self.store = MemoryVectorStore(None)
        self.ingestor = FakeIngestor(self)
        self.retriever = FakeRetriever(self)
        self.pipeline = FakePipeline(self)

    def search_filter(self, principal: Principal, **kw: Any) -> SearchFilter:
        groups = principal.visible_groups() if principal.role not in ("owner", "admin") else ["*"]
        return SearchFilter(tenant_id=principal.tenant_id, groups=groups, **kw)


@pytest.fixture
def fake_c(tmp_path: Path) -> FakeContainer:
    return FakeContainer(tmp_path)
