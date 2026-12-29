from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from docthread.core.errors import Forbidden, NotFound, PIIRejected, UnsupportedFile, ValidationFailed
from docthread.core.models import Principal
from docthread.ingestion.pipeline import Ingestor, IngestResult, chunk_id
from docthread.providers.embeddings import HashEmbedder

SAMPLE = Path(__file__).resolve().parents[3] / "data" / "sample" / "docs"


def chunks_of(c: Any, tenant: str, source: str | None = None) -> list[Any]:
    return [ch for ch in c.store.iter_chunks(tenant) if source is None or ch.source == source]


def search(c: Any, principal: Principal, q: str, k: int = 10) -> list[Any]:
    return c.store.search(c.embedder.embed([q])[0], k, c.search_filter(principal))


def test_ingest_stamps_metadata_and_ids(c: Any, member: Principal, md_bytes: bytes) -> None:
    res = c.ingestor.ingest_bytes(
        md_bytes, "handbook.md", member, metadata={"owner": "ops", "tenant_id": "evil"}
    )
    assert isinstance(res, IngestResult) and res.chunks >= 1 and not res.skipped and res.file_type == "md"
    chunks = chunks_of(c, "t1")
    assert len(chunks) == res.chunks
    for i, ch in enumerate(sorted(chunks, key=lambda x: x.metadata["chunk_index"])):
        m = ch.metadata
        assert {
            "tenant_id",
            "groups",
            "file_type",
            "page",
            "section",
            "content_hash",
            "ingested_at",
            "chunk_index",
        } <= set(m)
        assert m["tenant_id"] == "t1" and m["groups"] == ["public"] and m["chunk_index"] == i
        assert m["owner"] == "ops" and m["content_hash"] == res.content_hash
        assert re.fullmatch(r"c_[0-9a-f]{12}", ch.id) and ch.id == chunk_id("t1", "handbook.md", i, ch.text)
        assert ch.embedding is not None
    assert len(c.bm25) == res.chunks


def test_markdown_strategy_sets_section(make_container: Any, member: Principal, md_bytes: bytes) -> None:
    c = make_container(chunk_strategy="markdown")
    c.ingestor.ingest_bytes(md_bytes, "handbook.md", member)
    sections = {ch.metadata["section"] for ch in chunks_of(c, "t1")}
    assert "Brightvale handbook > Billing" in sections and "Brightvale handbook > Outages" in sections


def test_unchanged_content_is_skipped(c: Any, member: Principal, md_bytes: bytes) -> None:
    first = c.ingestor.ingest_bytes(md_bytes, "handbook.md", member)
    again = c.ingestor.ingest_bytes(md_bytes, "handbook.md", member)
    assert again.skipped and again.chunks == first.chunks and "unchanged" in again.warnings[0]


def test_changed_content_replaces_old_chunks(make_container: Any, member: Principal, md_bytes: bytes) -> None:
    c = make_container(chunk_size=20, chunk_overlap=0)
    c.ingestor.ingest_bytes(md_bytes, "handbook.md", member)
    old_ids = {ch.id for ch in chunks_of(c, "t1")}
    res = c.ingestor.ingest_bytes(b"# New\n\nOnly one short line now.", "handbook.md", member)
    new = chunks_of(c, "t1")
    assert len(new) == res.chunks == 1 and not old_ids & {ch.id for ch in new}
    assert len(c.bm25) == 1
    assert c.bm25.search("late fee capped", 5, c.search_filter(member)) == []


def test_delete_happens_only_after_embedding_succeeds(c: Any, member: Principal, md_bytes: bytes) -> None:
    c.ingestor.ingest_bytes(md_bytes, "handbook.md", member)
    before = len(chunks_of(c, "t1"))

    class Broken:
        dim, name = 384, "broken"

        def embed(self, texts: list[str]) -> list[list[float]]:
            raise RuntimeError("embedding service down")

    c.embedder = Broken()
    with pytest.raises(RuntimeError):
        c.ingestor.ingest_bytes(md_bytes + b"\nchanged", "handbook.md", member)
    assert len(chunks_of(c, "t1")) == before  # old version still searchable


def test_delete_source(c: Any, member: Principal, md_bytes: bytes) -> None:
    c.ingestor.ingest_bytes(md_bytes, "handbook.md", member)
    n = c.ingestor.delete_source("handbook.md", member)
    assert n > 0 and chunks_of(c, "t1") == [] and len(c.bm25) == 0
    assert c.ingestor.list_documents(member) == []
    with pytest.raises(NotFound):
        c.ingestor.delete_source("handbook.md", member)


def test_group_permissions(
    c: Any, member: Principal, crew_member: Principal, admin: Principal, viewer: Principal, md_bytes: bytes
) -> None:
    with pytest.raises(Forbidden):
        c.ingestor.ingest_bytes(md_bytes, "a.md", member, groups=["field-crew"])
    with pytest.raises(Forbidden):
        c.ingestor.ingest_bytes(md_bytes, "a.md", viewer)
    with pytest.raises(ValidationFailed):
        c.ingestor.ingest_bytes(md_bytes, "a.md", admin, groups=["*"])
    assert c.ingestor.ingest_bytes(md_bytes, "crew.md", crew_member, groups=["field-crew"]).chunks
    assert c.ingestor.ingest_bytes(md_bytes, "fin.md", admin, groups=["finance"]).chunks
    assert search(c, member, "late fee") == []  # member sees neither field-crew nor finance
    assert {s.chunk.source for s in search(c, crew_member, "late fee")} == {"crew.md"}
    assert [d["source"] for d in c.ingestor.list_documents(member)] == []
    with pytest.raises(Forbidden):
        c.ingestor.delete_source("crew.md", member)
    with pytest.raises(NotFound):
        c.ingestor.get_document("crew.md", member)
    with pytest.raises(Forbidden):  # a member cannot overwrite a document they cannot manage
        c.ingestor.ingest_bytes(b"# hijack", "crew.md", member)
    doc = c.ingestor.get_document("crew.md", crew_member, include_chunks=True)
    assert doc["groups"] == ["field-crew"] and doc["chunks_detail"]


def test_groups_change_triggers_reingest(c: Any, admin: Principal, md_bytes: bytes) -> None:
    c.ingestor.ingest_bytes(md_bytes, "a.md", admin)
    res = c.ingestor.ingest_bytes(md_bytes, "a.md", admin, groups=["finance"])
    assert not res.skipped and all(ch.groups == ["finance"] for ch in chunks_of(c, "t1"))


def test_pii_reject_stores_nothing(make_container: Any, member: Principal, tmp_path: Path) -> None:
    c = make_container(pii_policy="reject")
    with pytest.raises(PIIRejected):
        c.ingestor.ingest_bytes(b"Contact ravi@example.com for refunds.", "contacts.md", member)
    assert chunks_of(c, "t1") == [] and len(c.bm25) == 0 and c.ingestor.list_rows("t1") == []
    assert not (tmp_path / "originals").exists()


def test_pii_redact(make_container: Any, member: Principal) -> None:
    c = make_container(pii_policy="redact")
    res = c.ingestor.ingest_bytes(b"Contact ravi@example.com or 123-45-6789.", "contacts.txt", member)
    assert res.pii_found == {"EMAIL": 1, "SSN": 1} and res.pii_action == "redacted"
    text = " ".join(ch.text for ch in chunks_of(c, "t1"))
    assert "ravi@example.com" not in text and "[REDACTED:EMAIL]" in text and "[REDACTED:SSN]" in text


def test_pii_off(make_container: Any, member: Principal) -> None:
    c = make_container(pii_policy="off")
    res = c.ingestor.ingest_bytes(b"Contact ravi@example.com", "c.txt", member)
    assert res.pii_action == "off" and "ravi@example.com" in chunks_of(c, "t1")[0].text


def test_tenant_isolation(c: Any, member: Principal, other_tenant: Principal, md_bytes: bytes) -> None:
    c.ingestor.ingest_bytes(md_bytes, "handbook.md", member)
    assert search(c, other_tenant, "late fee") == []
    assert c.bm25.search("late fee", 5, c.search_filter(other_tenant)) == []
    assert c.ingestor.list_documents(other_tenant) == []
    with pytest.raises(NotFound):
        c.ingestor.delete_source("handbook.md", other_tenant)
    c.ingestor.ingest_bytes(md_bytes, "handbook.md", other_tenant)  # same name, separate tenant
    assert len(chunks_of(c, "t1")) == len(chunks_of(c, "t2"))
    assert not {ch.id for ch in chunks_of(c, "t1")} & {ch.id for ch in chunks_of(c, "t2")}


def test_reindex_uses_stored_originals(make_container: Any, member: Principal, md_bytes: bytes) -> None:
    c = make_container(chunk_size=800, chunk_strategy="recursive")
    c.ingestor.ingest_bytes(md_bytes, "handbook.md", member)
    assert len(chunks_of(c, "t1")) == 1
    c.settings.chunk_size, c.settings.chunk_overlap = 20, 0
    results = c.ingestor.reindex(member)
    assert len(results) == 1 and results[0].chunks == len(chunks_of(c, "t1")) > 1
    with pytest.raises(NotFound):
        c.ingestor.reindex(member, ["nope.md"])


def test_reindex_reports_missing_original(
    make_container: Any, member: Principal, md_bytes: bytes, tmp_path: Path
) -> None:
    c = make_container()
    c.ingestor.ingest_bytes(md_bytes, "handbook.md", member)
    for f in (tmp_path / "originals").rglob("*"):
        if f.is_file():
            f.unlink()
    res = c.ingestor.reindex(member)
    assert res[0].skipped and "original not found" in res[0].warnings[0]


def test_stale_sources(c: Any, member: Principal, md_bytes: bytes) -> None:
    now = datetime.now(UTC)
    c.ingestor.clock = lambda: now - timedelta(days=120)
    c.ingestor.ingest_bytes(md_bytes, "old.md", member)
    c.ingestor.clock = lambda: now
    c.ingestor.ingest_bytes(b"# fresh", "new.md", member)
    stale = c.ingestor.stale_sources(member)
    assert [s["source"] for s in stale] == ["old.md"] and stale[0]["age_days"] == 120


def test_ingest_path_walks_directory(c: Any, admin: Principal, tmp_path: Path) -> None:
    root = tmp_path / "docs"
    (root / "sub").mkdir(parents=True)
    (root / "a.md").write_text("# A\n\nalpha")
    (root / "sub" / "b.txt").write_text("beta")
    (root / "skip.zip").write_bytes(b"PK")
    (root / ".hidden.md").write_text("secret")
    results = c.ingestor.ingest_path(root, admin)
    assert [r.source for r in results] == ["a.md", "sub/b.txt"]
    rows = c.ingestor.list_rows("t1")
    assert all(r["origin"] and Path(r["origin"]).exists() for r in rows)
    with pytest.raises(NotFound):
        c.ingestor.ingest_path(tmp_path / "missing", admin)


def test_sample_docs(c: Any, admin: Principal) -> None:
    results = c.ingestor.ingest_path(SAMPLE, admin)
    assert len(results) == 5 and all(r.chunks >= 1 and not r.pii_found for r in results)


def test_embeds_in_batches_with_contextual_header(make_container: Any, member: Principal) -> None:
    calls: list[list[str]] = []
    inner = HashEmbedder(384)

    class Spy:
        dim, name = 384, "spy"

        def embed(self, texts: list[str]) -> list[list[float]]:
            calls.append(texts)
            return inner.embed(texts)

    c = make_container(embedding_batch_size=2, chunk_size=10, chunk_overlap=0, inject={"embedder": Spy()})
    text = b"\n\n".join(f"Paragraph number {i} talks about billing.".encode() for i in range(5))
    res = c.ingestor.ingest_bytes(text, "p.txt", member)
    assert res.chunks == 5 and [len(b) for b in calls] == [2, 2, 1]
    assert calls[0][0].startswith("Source: p.txt\n\n")
    assert all(not ch.text.startswith("Source:") for ch in chunks_of(c, "t1"))


def test_contextual_header_can_be_disabled(make_container: Any, member: Principal) -> None:
    seen: list[str] = []
    inner = HashEmbedder(384)

    class Spy:
        dim, name = 384, "spy"

        def embed(self, texts: list[str]) -> list[list[float]]:
            seen.extend(texts)
            return inner.embed(texts)

    c = make_container(inject={"embedder": Spy()})
    c.settings.__dict__["contextual_headers"] = False
    c.ingestor.ingest_bytes(b"plain words", "p.txt", member)
    assert seen == ["plain words"]


def test_cache_invalidated_after_writes(c: Any, member: Principal, md_bytes: bytes) -> None:
    calls: list[str] = []

    class Cache:
        def invalidate_tenant(self, tenant_id: str) -> None:
            calls.append(tenant_id)

    c.cache = Cache()
    c.ingestor.ingest_bytes(md_bytes, "a.md", member)
    c.ingestor.delete_source("a.md", member)
    assert calls == ["t1", "t1"]


def test_missing_cache_module_is_tolerated(c: Any, member: Principal, md_bytes: bytes) -> None:
    class Boom:
        def invalidate_tenant(self, tenant_id: str) -> None:
            raise ImportError("no cache yet")

    c.cache = Boom()
    assert c.ingestor.ingest_bytes(md_bytes, "a.md", member).chunks


def test_bad_inputs(c: Any, member: Principal) -> None:
    with pytest.raises(ValidationFailed):
        c.ingestor.ingest_bytes(b"x", "../etc/passwd.md", member)
    with pytest.raises(UnsupportedFile):
        c.ingestor.ingest_bytes(b"x", "tool.exe", member)
    res = c.ingestor.ingest_bytes(b"   ", "blank.txt", member)
    assert res.chunks == 0 and "no text extracted" in res.warnings


def test_metrics(c: Any, member: Principal, md_bytes: bytes) -> None:
    from docthread.observability.metrics import DOCUMENTS, INGEST_CHUNKS

    before = INGEST_CHUNKS._value.get()
    res = c.ingestor.ingest_bytes(md_bytes, "a.md", member)
    assert INGEST_CHUNKS._value.get() == before + res.chunks
    assert DOCUMENTS.labels("t1")._value.get() == 1


def test_documents_table_and_new_ingestor_share_state(c: Any, member: Principal, md_bytes: bytes) -> None:
    c.ingestor.ingest_bytes(md_bytes, "a.md", member)
    again = Ingestor(c)  # table creation is idempotent
    assert [r["source"] for r in again.list_rows("t1")] == ["a.md"]
    assert again.read_original("t1", again.list_rows("t1")[0]["content_hash"]) == md_bytes
