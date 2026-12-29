"""Periodic maintenance: re-ingest sources whose file changed on disk, and report stale documents.

    python -m docthread.workers.scheduler --interval 3600

Only sources ingested from a path (`Ingestor.ingest_path`) have an `origin` to re-check; uploads do not.
"""

from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path
from typing import Any

from docthread.core.db import loads
from docthread.core.models import Principal, sha256

log = logging.getLogger("docthread.scheduler")


def system_principal(tenant_id: str) -> Principal:
    return Principal(
        user_id="system:scheduler", tenant_id=tenant_id, role="admin", groups=[], auth_method="internal"
    )


def tenants(c: Any) -> list[str]:
    return [r["tenant_id"] for r in c.db.query("SELECT DISTINCT tenant_id FROM documents ORDER BY tenant_id")]


def scan_once(c: Any) -> dict[str, Any]:
    """One pass over every tenant. Returns {reindexed: [...], missing: [...], stale: {tenant: [...]}}."""
    ing = c.ingestor
    report: dict[str, Any] = {"reindexed": [], "missing": [], "stale": {}}
    for tenant in tenants(c):
        principal = system_principal(tenant)
        for row in ing.list_rows(tenant):
            origin = row.get("origin")
            if not origin:
                continue
            path = Path(origin)
            if not path.is_file():
                report["missing"].append({"tenant_id": tenant, "source": row["source"]})
                continue
            data = path.read_bytes()
            if sha256(data) == row["content_hash"]:
                continue
            res = ing.ingest_bytes(
                data,
                row["source"],
                principal,
                loads(row["groups"], ["public"]),
                loads(row["metadata"], {}),
                origin=origin,
            )
            report["reindexed"].append({"tenant_id": tenant, "source": row["source"], "chunks": res.chunks})
        stale = ing.stale_sources(principal)
        if stale:
            report["stale"][tenant] = [{"source": s["source"], "age_days": s["age_days"]} for s in stale]
            log.warning(
                "tenant %s has %d stale document(s): %s",
                tenant,
                len(stale),
                ", ".join(s["source"] for s in stale[:10]),
            )
    log.info("scheduler pass: %d reindexed, %d missing", len(report["reindexed"]), len(report["missing"]))
    return report


def run_scheduler(
    c: Any, interval_s: float = 3600.0, *, max_runs: int | None = None, sleep: Any = time.sleep
) -> list[dict[str, Any]]:
    """Run `scan_once` every `interval_s` seconds (forever unless `max_runs` is set)."""
    reports, runs = [], 0
    while max_runs is None or runs < max_runs:
        try:
            reports.append(scan_once(c))
        except Exception:  # noqa: BLE001 - keep the loop alive; the error is logged
            log.exception("scheduler pass failed")
        runs += 1
        if max_runs is None or runs < max_runs:
            sleep(interval_s)
    return reports


def main(argv: list[str] | None = None) -> int:
    from docthread.container import get_container

    ap = argparse.ArgumentParser(description="DocThread re-index scheduler")
    ap.add_argument("--interval", type=float, default=3600.0)
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    run_scheduler(get_container(), args.interval, max_runs=1 if args.once else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
