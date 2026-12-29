"""The ingestion pipeline: the only code path that writes the vector store and the BM25 index.

ingest_bytes(data, filename, principal):
  1. permission + group checks         5. chunk (strategy from settings) + metadata stamp
  2. size limit, pick a loader         6. embed in batches
  3. skip if sha256 is unchanged       7. delete the source's old chunks (store AND bm25), then upsert
  4. load + PII scan (nothing stored   8. record in `documents`, keep the original bytes for reindex,
     yet; `reject` stops here)            invalidate the tenant's answer cache, update metrics
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import BaseModel, Field

from docthread.core.db import dumps, loads
from docthread.core.errors import Forbidden, NotFound, UnsupportedFile, ValidationFailed
from docthread.core.models import Chunk, Document, Principal, sha256
from docthread.ingestion import loaders
from docthread.ingestion.chunking import chunker_from_container, contextual_text
from docthread.ingestion.pii import apply_policy

log = logging.getLogger("docthread.ingestion")

WRITE_ROLES = frozenset({"owner", "admin", "member"})
ADMIN_ROLES = frozenset({"owner", "admin"})
RESERVED_META = frozenset(
    {
        "tenant_id",
        "groups",
        "file_type",
        "page",
        "section",
        "content_hash",
        "ingested_at",
        "chunk_index",
        "source",
    }
)

DOCUMENTS_DDL = """
CREATE TABLE IF NOT EXISTS documents (
    tenant_id TEXT NOT NULL,
    source TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    groups TEXT NOT NULL,
    file_type TEXT,
    chunks INTEGER NOT NULL DEFAULT 0,
    metadata TEXT,
    origin TEXT,
    ingested_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, source)
);
"""


class IngestResult(BaseModel):
    source: str
    chunks: int = 0
    skipped: bool = False
    pii_found: dict[str, int] = Field(default_factory=dict)
    pii_action: str = "none"
    file_type: str = ""
    content_hash: str = ""
    warnings: list[str] = Field(default_factory=list)


class Prepared(BaseModel):
    """Everything computed for one file before any write happens."""

    result: IngestResult
    chunks: list[Chunk] = Field(default_factory=list)
    groups: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def require_writer(principal: Principal) -> None:
    if principal.role not in WRITE_ROLES:
        raise Forbidden("your role cannot add or change documents", details={"role": principal.role})


def resolve_groups(principal: Principal, groups: list[str] | None) -> list[str]:
    """Members may only label documents with groups they belong to (plus 'public'); admins any group."""
    clean = sorted({g.strip() for g in (groups or ["public"]) if g and g.strip()}) or ["public"]
    if "*" in clean:
        raise ValidationFailed("'*' is not a valid document group")
    if principal.role not in ADMIN_ROLES:
        allowed = set(principal.visible_groups())
        denied = [g for g in clean if g not in allowed]
        if denied:
            raise Forbidden("you can only assign groups you belong to", details={"groups": denied})
    return clean


def can_manage(principal: Principal, doc_groups: list[str]) -> bool:
    if principal.role in ADMIN_ROLES:
        return True
    return principal.role in WRITE_ROLES and set(doc_groups) <= set(principal.visible_groups())


def can_see(principal: Principal, doc_groups: list[str]) -> bool:
    return principal.role in ADMIN_ROLES or bool(set(doc_groups) & set(principal.visible_groups()))


def clean_source(name: str) -> str:
    """A safe, stable source name: forward slashes, no '..', no leading '/'."""
    parts = [p for p in PurePosixPath(name.replace("\\", "/")).parts if p not in ("", ".", "/")]
    if not parts or any(p == ".." for p in parts):
        raise ValidationFailed("invalid filename", details={"filename": name})
    return "/".join(parts)[:300]


def chunk_id(tenant_id: str, source: str, index: int, text: str) -> str:
    return "c_" + sha256(f"{tenant_id}|{source}|{index}|{text}")[:12]


class Ingestor:
    def __init__(self, c: Any, *, clock: Callable[[], datetime] | None = None) -> None:
        self.c = c
        self.clock = clock or (lambda: datetime.now(UTC))
        self._write_lock = threading.RLock()
        c.db.executescript(DOCUMENTS_DDL)

    # ------------------------------------------------------------------ paths

    @property
    def originals_dir(self) -> Path:
        return Path(self.c.settings.data_dir) / "originals"

    def original_path(self, tenant_id: str, content_hash: str) -> Path:
        safe_tenant = (
            tenant_id if tenant_id.replace("-", "").replace("_", "").isalnum() else sha256(tenant_id)[:16]
        )
        return self.originals_dir / safe_tenant / content_hash

    def save_original(self, tenant_id: str, data: bytes) -> str:
        digest = sha256(data)
        path = self.original_path(tenant_id, digest)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
        return digest

    def read_original(self, tenant_id: str, content_hash: str) -> bytes | None:
        path = self.original_path(tenant_id, content_hash)
        return path.read_bytes() if path.exists() else None

    # ------------------------------------------------------------------ public API

    def ingest_bytes(
        self,
        data: bytes,
        filename: str,
        principal: Principal,
        groups: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        *,
        mime: str | None = None,
        force: bool = False,
        origin: str | None = None,
    ) -> IngestResult:
        prepared = self.prepare(data, filename, principal, groups, metadata, mime=mime, force=force)
        if prepared.result.skipped:
            return prepared.result
        self.commit(prepared, principal, data, origin=origin)
        return prepared.result

    def ingest_path(
        self, path: str | Path, principal: Principal, groups: list[str] | None = None
    ) -> list[IngestResult]:
        """Ingest one file, or every supported file under a directory (sources are relative paths)."""
        root = Path(path)
        if not root.exists():
            raise NotFound(f"path not found: {path}")
        files = (
            [root]
            if root.is_file()
            else sorted(
                p
                for p in root.rglob("*")
                if p.is_file() and not any(part.startswith(".") for part in p.relative_to(root).parts)
            )
        )
        results = []
        for f in files:
            name = f.name if root.is_file() else f.relative_to(root).as_posix()
            if loaders.extension(name) not in loaders.supported_extensions():
                log.info("skipping unsupported file %s", name)
                continue
            results.append(
                self.ingest_bytes(f.read_bytes(), name, principal, groups, origin=str(f.resolve()))
            )
        return results

    def delete_source(self, source: str, principal: Principal) -> int:
        require_writer(principal)
        row = self._doc_row(principal.tenant_id, source)
        if row is None:
            raise NotFound(f"document '{source}' not found")
        if not can_manage(principal, loads(row["groups"], [])):
            raise Forbidden("you cannot delete this document")
        with self._write_lock:
            n = self.c.store.delete(tenant_id=principal.tenant_id, source=source)
            self.c.bm25.remove(tenant_id=principal.tenant_id, source=source)
            self.c.db.execute(
                "DELETE FROM documents WHERE tenant_id = ? AND source = ?", (principal.tenant_id, source)
            )
        self._after_write(principal.tenant_id)
        return n

    def reindex(self, principal: Principal, sources: list[str] | None = None) -> list[IngestResult]:
        """Re-chunk and re-embed from the stored originals (after a chunking or embedding change)."""
        require_writer(principal)
        rows = self.list_rows(principal.tenant_id)
        if sources is not None:
            wanted = set(sources)
            missing = wanted - {r["source"] for r in rows}
            if missing:
                raise NotFound("unknown sources", details={"sources": sorted(missing)})
            rows = [r for r in rows if r["source"] in wanted]
            for r in rows:
                if not can_manage(principal, loads(r["groups"], [])):
                    raise Forbidden(f"you cannot reindex '{r['source']}'")
        else:
            rows = [r for r in rows if can_manage(principal, loads(r["groups"], []))]
        out = []
        for r in rows:
            data = self.read_original(principal.tenant_id, r["content_hash"])
            if data is None:
                out.append(
                    IngestResult(
                        source=r["source"],
                        skipped=True,
                        file_type=r["file_type"] or "",
                        content_hash=r["content_hash"],
                        warnings=["original not found; not reindexed"],
                    )
                )
                continue
            out.append(
                self.ingest_bytes(
                    data,
                    r["source"],
                    principal,
                    loads(r["groups"], ["public"]),
                    loads(r["metadata"], {}),
                    force=True,
                    origin=r.get("origin"),
                )
            )
        return out

    def stale_sources(self, principal: Principal) -> list[dict[str, Any]]:
        days = int(getattr(self.c.settings, "stale_after_days", 90))
        cutoff = self.clock() - timedelta(days=days)
        out = []
        for r in self.list_documents(principal):
            updated = datetime.fromisoformat(r["updated_at"])
            if updated < cutoff:
                out.append({**r, "age_days": (self.clock() - updated).days})
        return out

    def list_documents(self, principal: Principal) -> list[dict[str, Any]]:
        out = []
        for r in self.list_rows(principal.tenant_id):
            groups = loads(r["groups"], [])
            if can_see(principal, groups):
                out.append(
                    {
                        "source": r["source"],
                        "chunks": r["chunks"],
                        "groups": groups,
                        "file_type": r["file_type"],
                        "content_hash": r["content_hash"],
                        "metadata": loads(r["metadata"], {}),
                        "ingested_at": r["ingested_at"],
                        "updated_at": r["updated_at"],
                    }
                )
        return out

    def get_document(self, source: str, principal: Principal, include_chunks: bool = False) -> dict[str, Any]:
        row = self._doc_row(principal.tenant_id, source)
        if row is None or not can_see(principal, loads(row["groups"], [])):
            raise NotFound(f"document '{source}' not found")
        doc = next(d for d in self.list_documents(principal) if d["source"] == source)
        if include_chunks:
            chunks = [ch for ch in self.c.store.iter_chunks(principal.tenant_id) if ch.source == source]
            chunks.sort(key=lambda ch: ch.metadata.get("chunk_index", 0))
            doc["chunks_detail"] = [
                {"chunk_id": ch.id, "text": ch.text, "metadata": ch.metadata} for ch in chunks
            ]
        return doc

    def list_rows(self, tenant_id: str) -> list[dict[str, Any]]:
        return self.c.db.query("SELECT * FROM documents WHERE tenant_id = ? ORDER BY source", (tenant_id,))

    # ------------------------------------------------------------------ prepare / commit

    def prepare(
        self,
        data: bytes,
        filename: str,
        principal: Principal,
        groups: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        *,
        mime: str | None = None,
        force: bool = False,
    ) -> Prepared:
        """Steps 1-6: checks, load, PII, chunk, embed. Writes nothing."""
        require_writer(principal)
        settings = self.c.settings
        source = clean_source(filename)
        grp = resolve_groups(principal, groups)
        loaders.check_size(data, getattr(settings, "max_upload_mb", 25))
        loaders.get_loader(source, mime)  # UnsupportedFile before any work
        digest = sha256(data)
        ftype = loaders.file_type_of(source)
        result = IngestResult(source=source, file_type=ftype, content_hash=digest)
        prev = self._doc_row(principal.tenant_id, source)
        if prev is not None and not can_manage(principal, loads(prev["groups"], [])):
            raise Forbidden(f"'{source}' exists and you cannot change it")
        if not force and prev and prev["content_hash"] == digest and sorted(loads(prev["groups"], [])) == grp:
            result.skipped, result.chunks = True, int(prev["chunks"])
            result.warnings.append("unchanged content; skipped")
            return Prepared(result=result, groups=grp)
        docs = loaders.load_bytes(data, source, mime=mime, max_mb=getattr(settings, "max_upload_mb", 25))
        docs += self._extras(data, source, ftype, result)
        docs = self._scan_pii(docs, source, result)
        user_meta = {k: v for k, v in (metadata or {}).items() if k not in RESERVED_META}
        chunks = self._chunk(docs, principal.tenant_id, source, grp, digest, user_meta)
        if not chunks:
            result.warnings.append("no text extracted")
        self._embed(chunks)
        result.chunks = len(chunks)
        return Prepared(result=result, chunks=chunks, groups=grp, metadata=user_meta)

    def commit(
        self,
        prepared: Prepared,
        principal: Principal,
        data: bytes,
        *,
        origin: str | None = None,
        store: Any = None,
        bm25: Any = None,
    ) -> None:
        """Step 7-8: replace the source's chunks, record the document, keep the original."""
        res, tenant = prepared.result, principal.tenant_id
        store = store if store is not None else self.c.store
        bm25 = bm25 if bm25 is not None else self.c.bm25
        keep = bool(getattr(self.c.settings, "keep_originals", True))
        with self._write_lock:
            store.delete(tenant_id=tenant, source=res.source)
            bm25.remove(tenant_id=tenant, source=res.source)
            if prepared.chunks:
                store.upsert(prepared.chunks)
                bm25.add(prepared.chunks)
            if keep:
                self.save_original(tenant, data)
            self._record(tenant, prepared, origin)
        self._register_tables(data, res, principal, prepared.groups)
        self._after_write(tenant, chunks=len(prepared.chunks))

    # ------------------------------------------------------------------ steps

    def _extras(self, data: bytes, source: str, ftype: str, result: IngestResult) -> list[Document]:
        if ftype != "pdf":
            return []
        try:
            from docthread.multimodal.pdf import extract_pdf_extras
        except ImportError:  # pragma: no cover
            return []
        docs, warnings = extract_pdf_extras(self.c, data, source)
        result.warnings += warnings
        return docs

    def _scan_pii(self, docs: list[Document], source: str, result: IngestResult) -> list[Document]:
        policy = getattr(self.c.settings, "pii_policy", "redact")
        totals: dict[str, int] = {}
        out = []
        for d in docs:
            outcome = apply_policy(d.text, policy, source=source)  # raises PIIRejected under 'reject'
            for k, v in outcome.counts.items():
                totals[k] = totals.get(k, 0) + v
            out.append(d.model_copy(update={"text": outcome.text}))
        result.pii_found = totals
        result.pii_action = "off" if policy == "off" else ("redacted" if totals else "none")
        return out

    def _chunk(
        self,
        docs: list[Document],
        tenant: str,
        source: str,
        groups: list[str],
        digest: str,
        user_meta: dict[str, Any],
    ) -> list[Chunk]:
        chunker = chunker_from_container(self.c)
        stamp = self._now()
        out: list[Chunk] = []
        for d in docs:
            for tc in chunker.split(d):
                idx = len(out)
                meta = {
                    **user_meta,
                    **{k: v for k, v in d.metadata.items() if k not in ("rows", "records")},
                    **tc.metadata,
                }
                meta.update(
                    tenant_id=tenant,
                    groups=groups,
                    file_type=d.metadata.get("file_type"),
                    page=d.metadata.get("page"),
                    section=tc.metadata.get("section") or d.metadata.get("section"),
                    content_hash=digest,
                    ingested_at=stamp,
                    chunk_index=idx,
                )
                meta.setdefault("content_type", "text")
                out.append(
                    Chunk(
                        id=chunk_id(tenant, source, idx, tc.text),
                        text=tc.text,
                        source=source,
                        tenant_id=tenant,
                        groups=groups,
                        metadata=meta,
                    )
                )
        return out

    def _embed(self, chunks: list[Chunk]) -> None:
        if not chunks:
            return
        header = bool(getattr(self.c.settings, "contextual_headers", True))
        texts = [
            contextual_text(ch.text, ch.source, ch.metadata.get("section"), ch.metadata.get("page"))
            if header
            else ch.text
            for ch in chunks
        ]
        batch = max(1, int(getattr(self.c.settings, "embedding_batch_size", 64)))
        vectors: list[list[float]] = []
        for i in range(0, len(texts), batch):
            vectors += self.c.embedder.embed(texts[i : i + batch])
        if len(vectors) != len(chunks):
            raise ValidationFailed("embedder returned the wrong number of vectors")
        for ch, v in zip(chunks, vectors, strict=True):
            ch.embedding = list(v)

    def _record(self, tenant: str, prepared: Prepared, origin: str | None) -> None:
        res, stamp = prepared.result, self._now()
        prev = self._doc_row(tenant, res.source)
        origin = origin or (prev or {}).get("origin")
        if prev is None:
            self.c.db.execute(
                "INSERT INTO documents (tenant_id, source, content_hash, groups, file_type, chunks, metadata,"
                " origin, ingested_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    tenant,
                    res.source,
                    res.content_hash,
                    dumps(prepared.groups),
                    res.file_type,
                    res.chunks,
                    dumps(prepared.metadata),
                    origin,
                    stamp,
                    stamp,
                ),
            )
        else:
            self.c.db.execute(
                "UPDATE documents SET content_hash = ?, groups = ?, file_type = ?, chunks = ?, metadata = ?,"
                " origin = ?, updated_at = ? WHERE tenant_id = ? AND source = ?",
                (
                    res.content_hash,
                    dumps(prepared.groups),
                    res.file_type,
                    res.chunks,
                    dumps(prepared.metadata),
                    origin,
                    stamp,
                    tenant,
                    res.source,
                ),
            )

    def _register_tables(
        self, data: bytes, res: IngestResult, principal: Principal, groups: list[str]
    ) -> None:
        if res.file_type not in ("csv", "xlsx") or not getattr(self.c.settings, "register_tables", True):
            return
        try:
            from docthread.multimodal.tables import register_file_tables

            register_file_tables(self.c, principal, data, res.source, res.file_type, groups)
        except (UnsupportedFile, ValidationFailed, ValueError) as exc:
            res.warnings.append(f"not registered as a SQL table: {exc}")

    def _after_write(self, tenant: str, chunks: int = 0) -> None:
        try:
            cache = self.c.cache
            cache.invalidate_tenant(tenant)
        except ImportError:
            pass  # cache module not built yet
        except Exception as exc:  # noqa: BLE001 - a cache problem must not fail an ingest
            log.warning("cache invalidation failed: %s", exc)
        try:
            from docthread.observability.metrics import DOCUMENTS, INGEST_CHUNKS

            if chunks:
                INGEST_CHUNKS.inc(chunks)
            row = self.c.db.one("SELECT COUNT(*) AS n FROM documents WHERE tenant_id = ?", (tenant,))
            DOCUMENTS.labels(tenant).set(int(row["n"]) if row else 0)
        except Exception:  # noqa: BLE001,S110
            pass

    def _now(self) -> str:
        return self.clock().isoformat(timespec="seconds")

    def _doc_row(self, tenant: str, source: str) -> dict[str, Any] | None:
        return self.c.db.one("SELECT * FROM documents WHERE tenant_id = ? AND source = ?", (tenant, source))
