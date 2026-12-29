"""Helpers for retrieval tests, imported by conftest and test files.

A mock-mode container with the sample docs indexed directly (the real ingestion pipeline belongs
to another package; here we embed and upsert by hand).
"""

from __future__ import annotations

from pathlib import Path

from docthread.config import Settings
from docthread.container import DocThread
from docthread.core.contracts import NullBudget
from docthread.core.models import Chunk, sha256

SAMPLE_DOCS = Path(__file__).resolve().parents[3] / "data" / "sample" / "docs"
GROUPS = {"field-crew-safety.md": ["field-crew"]}


def split_paragraphs(text: str) -> list[str]:
    """Simple splitter: blank-line separated blocks; a heading line sticks to the block below it."""
    out, heading = [], ""
    for block in [b.strip() for b in text.split("\n\n") if b.strip()]:
        if block.startswith("#") and "\n" not in block:
            heading = block.lstrip("# ")
            continue
        block = "\n".join(line.lstrip("# ") if line.startswith("#") else line for line in block.splitlines())
        out.append(f"{heading}\n{block}" if heading else block)
        heading = ""
    return out


def make_chunks(
    c: DocThread, tenant_id: str, docs: dict[str, str], groups: dict[str, list[str]] | None = None
) -> list[Chunk]:
    chunks = []
    for source, text in docs.items():
        for i, para in enumerate(split_paragraphs(text)):
            cid = "c_" + sha256(f"{tenant_id}|{source}|{i}|{para}")[:12]
            chunks.append(
                Chunk(
                    id=cid,
                    text=para,
                    source=source,
                    tenant_id=tenant_id,
                    groups=(groups or {}).get(source, ["public"]),
                    metadata={
                        "tenant_id": tenant_id,
                        "chunk_index": i,
                        "file_type": "md",
                        "section": para.split("\n", 1)[0][:40],
                    },
                )
            )
    vectors = c.embedder.embed([ch.text for ch in chunks])
    for ch, v in zip(chunks, vectors, strict=True):
        ch.embedding = v
    c.store.upsert(chunks)
    c.bm25.add(chunks)
    return chunks


def load_samples(c: DocThread, tenant_id: str = "t1") -> list[Chunk]:
    docs = {p.name: p.read_text() for p in sorted(SAMPLE_DOCS.glob("*.md"))}
    return make_chunks(c, tenant_id, docs, GROUPS)


def build_container(tmp_path: Path, overrides: dict[str, object] | None = None, **settings: object) -> DocThread:
    """Mock container; platform pieces owned by other packages are swapped for their Null versions."""
    base = {
        "env": "test",
        "mode": "mock",
        "data_dir": str(tmp_path),
        "database_url": "sqlite:///:memory:",
        "vector_store": "memory",
        "sql_route_db": str(tmp_path / "brightvale.db"),
        "guardrails_enabled": False,
        "cache_enabled": False,
    }
    defaults = {"budgets": NullBudget()}
    return DocThread(Settings(**{**base, **settings}), **{**defaults, **(overrides or {})})
