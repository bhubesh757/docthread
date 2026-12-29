"""Background jobs (ingest, reindex). Callers only see their own tenant's jobs."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from docthread.api.deps import get_container, require_permission, to_dict
from docthread.api.schemas import ERRORS, JobOut
from docthread.core.errors import NotFound
from docthread.core.models import Principal

router = APIRouter(prefix="/v1/jobs", tags=["jobs"], responses=ERRORS)
read = require_permission("documents:read")


@router.get("", response_model=list[JobOut], summary="List recent jobs")
def list_jobs(principal: Principal = Depends(read), c: Any = Depends(get_container)) -> list[Any]:
    return to_dict(c.jobs.list(principal))


@router.get("/{job_id}", response_model=JobOut, summary="One job")
def get_job(
    job_id: str, principal: Principal = Depends(read), c: Any = Depends(get_container)
) -> dict[str, Any]:
    job = c.jobs.get(job_id, principal)
    if not job:
        raise NotFound(f"Job {job_id!r} not found")
    return to_dict(job)
