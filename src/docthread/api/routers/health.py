"""Kubernetes probes and Prometheus scrape endpoint (no auth, no /v1 prefix)."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from docthread.api.deps import get_container
from docthread.api.schemas import HealthOut
from docthread.observability.metrics import REGISTRY

router = APIRouter(tags=["health"])
log = logging.getLogger("docthread.api.health")


@router.get("/healthz", response_model=HealthOut, summary="Liveness: the process is up")
def healthz() -> HealthOut:
    return HealthOut(status="ok")


def _check(name: str, fn: Any) -> dict[str, Any]:
    try:
        result = fn()
    except Exception as exc:  # noqa: BLE001 - a probe reports, it does not raise
        log.warning("readiness check %s failed: %s", name, type(exc).__name__)
        return {"ok": False, "error": type(exc).__name__}
    if isinstance(result, dict):
        ok = bool(result.get("ok", result.get("status", "ok") in ("ok", "up", True)))
        return {**result, "ok": ok}
    return {"ok": bool(result)}


def readiness(c: Any) -> tuple[bool, dict[str, Any]]:
    checks = {
        "database": _check("database", c.db.ping),
        "vector_store": _check("vector_store", c.store.health),
    }
    try:
        queue_health = getattr(c.jobs, "health", None)
    except ImportError:
        queue_health = None
    if queue_health is not None:
        checks["queue"] = _check("queue", queue_health)
    return all(v["ok"] for v in checks.values()), checks


@router.get(
    "/readyz",
    response_model=HealthOut,
    summary="Readiness: dependencies reachable",
    responses={503: {"model": HealthOut}},
)
def readyz(c: Any = Depends(get_container)) -> JSONResponse:
    ok, checks = readiness(c)
    return JSONResponse(
        {"status": "ok" if ok else "degraded", "checks": checks}, status_code=200 if ok else 503
    )


@router.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)
