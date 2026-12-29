"""Admin dashboard data: usage, cost, cache, guardrails, feedback, and the audit log."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Query

from docthread.api.deps import get_container, require_permission, to_dict
from docthread.api.schemas import ERRORS, StatsOut
from docthread.core.models import Principal
from docthread.observability.metrics import CACHE, GUARDRAIL

router = APIRouter(prefix="/v1/admin", tags=["admin"], responses=ERRORS)
log = logging.getLogger("docthread.api.admin")


def counter_total(counter: Any, **match: str) -> float:
    """Sum a labelled Prometheus counter's samples whose labels match."""
    total = 0.0
    for metric in counter.collect():
        for s in metric.samples:
            if s.name.endswith("_total") and all(s.labels.get(k) == v for k, v in match.items()):
                total += s.value
    return total


def cache_hit_rate() -> float:
    hits, misses = counter_total(CACHE, result="hit"), counter_total(CACHE, result="miss")
    return round(hits / (hits + misses), 4) if hits + misses else 0.0


def count_sessions(c: Any, tenant_id: str) -> int:
    counter = getattr(c.sessions, "count", None)
    if counter is not None:
        try:
            return int(counter(tenant_id))
        except TypeError:
            pass
    try:
        row = c.db.one("SELECT COUNT(*) AS n FROM chat_sessions WHERE tenant_id = ?", [tenant_id])
    except Exception:  # noqa: BLE001 - table may live in Redis instead
        return 0
    return int(row["n"]) if row else 0


def usage(c: Any, tenant_id: str, days: int) -> dict[str, Any]:
    try:
        return to_dict(c.budgets.usage_summary(tenant_id, days)) or {}
    except (ImportError, AttributeError):
        log.warning("budget manager unavailable; usage stats are empty")
        return {}


def build_stats(c: Any, principal: Principal, days: int = 7) -> dict[str, Any]:
    tid = principal.tenant_id
    sources = c.store.list_sources(tid, None)
    u = usage(c, tid, days)
    by_day = list(u.get("by_day", []))
    today = by_day[-1] if by_day else {}
    guard_blocks = u.get("guard_blocks_24h")
    if guard_blocks is None:
        guard_blocks = counter_total(GUARDRAIL, action="block")
    return {
        "documents": len(sources),
        "chunks": sum(int(s.get("chunks", 0)) for s in sources),
        "sessions": count_sessions(c, tid),
        "requests_24h": int(u.get("requests_24h", today.get("requests", 0)) or 0),
        "tokens_24h": int(u.get("tokens_24h", today.get("tokens", 0)) or 0),
        "cost_24h": float(u.get("cost_24h", today.get("cost_usd", 0.0)) or 0.0),
        "cache_hit_rate": cache_hit_rate(),
        "guard_blocks_24h": int(guard_blocks),
        "feedback": c.feedback.counts(tid),
        "by_day": by_day,
        "budget": {k: v for k, v in u.items() if k not in ("by_day",)},
    }


@router.get("/stats", response_model=StatsOut, summary="Tenant dashboard numbers")
def stats(
    days: int = Query(7, ge=1, le=90),
    principal: Principal = Depends(require_permission("admin:read")),
    c: Any = Depends(get_container),
) -> dict[str, Any]:
    return build_stats(c, principal, days)


@router.get("/audit", response_model=list[dict[str, Any]], summary="Audit log, newest first")
def audit(
    limit: int = Query(100, ge=1, le=1000),
    action: str | None = Query(None, max_length=80),
    principal: Principal = Depends(require_permission("audit:read")),
    c: Any = Depends(get_container),
) -> list[dict[str, Any]]:
    return to_dict(c.auth.list_audit(principal, limit=limit, action=action))
