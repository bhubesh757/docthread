"""What each job kind does. Also the entry point RQ workers call (`run_job`)."""

from __future__ import annotations

from typing import Any

from docthread.core.errors import NotFound, ValidationFailed
from docthread.core.models import Principal


def principal_from_payload(payload: dict[str, Any]) -> Principal:
    p = payload.get("principal") or {}
    if not p.get("tenant_id"):
        raise ValidationFailed("job payload has no principal")
    return Principal(
        user_id=p.get("user_id", "system"),
        tenant_id=p["tenant_id"],
        role=p.get("role", "member"),
        groups=p.get("groups") or [],
        auth_method="internal",
    )


def execute(c: Any, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    principal = principal_from_payload(payload)
    ing = c.ingestor
    if kind == "ingest":
        data = ing.read_original(principal.tenant_id, payload["sha256"])
        if data is None:
            raise NotFound("uploaded file is no longer in the originals store")
        res = ing.ingest_bytes(
            data,
            payload["filename"],
            principal,
            payload.get("groups"),
            payload.get("metadata"),
            mime=payload.get("mime"),
        )
        return res.model_dump()
    if kind == "reindex":
        results = ing.reindex(principal, payload.get("sources"))
        return {"results": [r.model_dump() for r in results], "count": len(results)}
    if kind == "delete":
        return {"source": payload["source"], "deleted": ing.delete_source(payload["source"], principal)}
    raise ValidationFailed(f"unknown job kind '{kind}'")


def run_job(job_id: str) -> None:
    """RQ entry point: rebuild the container in the worker process and run the job by id."""
    from docthread.container import get_container

    get_container().jobs.run(job_id)
