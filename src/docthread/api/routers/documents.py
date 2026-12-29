"""Documents: upload (inline or as a background job), list, inspect, delete, reindex, find stale ones.

Every write goes through c.ingestor (or a worker that calls it), the only code allowed to write indexes.
The ingestor also enforces who may label a document with which groups.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from fastapi.responses import JSONResponse

from docthread.api.deps import get_container, require_permission, to_dict
from docthread.api.schemas import ERRORS, IngestResultOut, JobAccepted, JobOut, ReindexRequest, SourceOut
from docthread.core.errors import ValidationFailed
from docthread.core.models import Principal

router = APIRouter(prefix="/v1/documents", tags=["documents"], responses=ERRORS)
read = require_permission("documents:read")
write = require_permission("documents:write")
_UPLOAD_RESPONSES: dict[int | str, dict[str, Any]] = {
    201: {"model": IngestResultOut, "description": "Ingested inline (sync=true)"},
    202: {"model": JobAccepted, "description": "Queued as a background job"},
}


def parse_groups(raw: str | None) -> list[str] | None:
    """`"public, field-crew"` -> `["public", "field-crew"]`; empty -> None (ingestor defaults to public)."""
    groups = [g.strip() for g in (raw or "").split(",") if g.strip()]
    return groups or None


def parse_metadata(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValidationFailed("metadata must be a JSON object") from exc
    if not isinstance(data, dict):
        raise ValidationFailed("metadata must be a JSON object")
    return data


@router.post("", status_code=201, summary="Upload a document", responses=_UPLOAD_RESPONSES)
async def upload(
    file: UploadFile = File(..., description="PDF, DOCX, XLSX, CSV, HTML, Markdown or text"),
    groups: str | None = Form(None, examples=["public,field-crew"]),
    metadata: str | None = Form(None, examples=['{"owner": "billing-team"}']),
    sync: bool = Query(False, description="Ingest inline and return the IngestResult"),
    principal: Principal = Depends(write),
    c: Any = Depends(get_container),
) -> JSONResponse:
    filename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    if not filename:
        raise ValidationFailed("file needs a filename")
    data = await file.read()
    if not data:
        raise ValidationFailed("file is empty")
    group_list, meta = parse_groups(groups), parse_metadata(metadata)
    mime = file.content_type if file.content_type not in (None, "", "application/octet-stream") else None
    if sync:
        result = c.ingestor.ingest_bytes(
            data, filename, principal, groups=group_list, metadata=meta, mime=mime
        )
        c.auth.audit(principal, "document.upload", filename, {"sync": True})
        return JSONResponse(to_dict(result), status_code=201)
    # The queue moves the bytes to the originals store and keeps only their sha256 in the jobs table.
    payload = {"filename": filename, "data": data, "groups": group_list, "metadata": meta, "mime": mime}
    job = to_dict(c.jobs.submit("ingest", payload, principal))
    c.auth.audit(principal, "document.upload", filename, {"sync": False, "job_id": job.get("id")})
    body = {"job_id": job.get("id"), "source": filename, "status": job.get("status", "queued")}
    return JSONResponse(body, status_code=202)


@router.get("", response_model=list[SourceOut], summary="List sources you can see")
def list_documents(principal: Principal = Depends(read), c: Any = Depends(get_container)) -> list[Any]:
    return to_dict(c.ingestor.list_documents(principal))


@router.get("/stale", response_model=list[dict[str, Any]], summary="Sources not updated recently")
def stale(principal: Principal = Depends(read), c: Any = Depends(get_container)) -> list[Any]:
    return to_dict(c.ingestor.stale_sources(principal))


@router.post("/reindex", response_model=JobOut, status_code=202, summary="Re-ingest sources as a job")
def reindex(
    body: ReindexRequest | None = None, principal: Principal = Depends(write), c: Any = Depends(get_container)
) -> dict[str, Any]:
    sources = body.sources if body else None
    job = to_dict(c.jobs.submit("reindex", {"sources": sources}, principal))
    c.auth.audit(principal, "document.reindex", ",".join(sources or ["*"]), {"job_id": job.get("id")})
    return job


@router.get("/{source:path}", response_model=dict[str, Any], summary="One source")
def get_document(
    source: str,
    include_chunks: bool = False,
    principal: Principal = Depends(read),
    c: Any = Depends(get_container),
) -> dict[str, Any]:
    return to_dict(c.ingestor.get_document(source, principal, include_chunks=include_chunks))


@router.delete("/{source:path}", status_code=204, summary="Delete a source", response_class=Response)
def delete_document(
    source: str,
    principal: Principal = Depends(require_permission("documents:delete")),
    c: Any = Depends(get_container),
) -> Response:
    removed = c.ingestor.delete_source(source, principal)  # NotFound / Forbidden come from the ingestor
    c.auth.audit(principal, "document.delete", source, {"chunks": removed})
    return Response(status_code=204)
