"""Background jobs for ingestion: a `jobs` table plus three ways to run them.

- inline: run in the calling thread (tests, CLI).
- thread: a ThreadPoolExecutor inside the API process (default, zero setup).
- rq:     Redis + RQ; run `python -m docthread.workers.worker` in one or more worker pods.
- db:     only write the row; a polling worker (`python -m docthread.workers.worker --poll`) picks it up.

Every job row lives in c.db, so status survives restarts and any process can answer GET /v1/jobs/{id}.
A job is claimed with a conditional UPDATE (status queued -> running), so two workers never run it twice.
Transient failures are retried with exponential backoff up to DOCTHREAD_JOB_MAX_RETRIES; client errors
(unsupported file, PII rejected, forbidden) fail at once.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

from docthread.core.db import dumps, loads
from docthread.core.errors import DocThreadError, Forbidden, NotFound, ValidationFailed
from docthread.core.models import Principal, new_id

log = logging.getLogger("docthread.workers")

KINDS = ("ingest", "reindex", "delete")
JOBS_DDL = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_id TEXT,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    payload TEXT,
    result TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_tenant_idx ON jobs (tenant_id, created_at);
CREATE INDEX IF NOT EXISTS jobs_status_idx ON jobs (status, created_at);
"""


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="milliseconds")


def is_retryable(exc: BaseException) -> bool:
    """Client errors (4xx) will fail the same way again; everything else may be transient."""
    return not (isinstance(exc, DocThreadError) and 400 <= exc.status_code < 500)


class JobQueue:
    def __init__(
        self,
        c: Any,
        *,
        backend: str | None = None,
        sleep: Callable[[float], None] = time.sleep,
        base_delay: float = 1.0,
        max_delay: float = 60.0,
    ) -> None:
        self.c = c
        self.backend = backend or getattr(c.settings, "queue_backend", "thread")
        self.max_retries = int(getattr(c.settings, "job_max_retries", 3))
        self.sleep, self.base_delay, self.max_delay = sleep, base_delay, max_delay
        self._executor: ThreadPoolExecutor | None = None
        self._lock = threading.Lock()
        c.db.executescript(JOBS_DDL)

    # ------------------------------------------------------------------ public API

    def submit(self, kind: str, payload: dict[str, Any], principal: Principal) -> dict[str, Any]:
        if kind not in KINDS:
            raise ValidationFailed(f"unknown job kind '{kind}'", details={"kinds": list(KINDS)})
        if principal.role not in ("owner", "admin", "member"):
            raise Forbidden("your role cannot submit ingestion jobs")
        stored = self._store_payload(kind, dict(payload), principal)
        job_id, stamp = new_id("job"), _iso(_now())
        self.c.db.execute(
            "INSERT INTO jobs (id, tenant_id, user_id, kind, status, attempts, payload, created_at,"
            " updated_at)"
            " VALUES (?, ?, ?, ?, 'queued', 0, ?, ?, ?)",
            (job_id, principal.tenant_id, principal.user_id, kind, dumps(stored), stamp, stamp),
        )
        self._update_gauges()
        self._dispatch(job_id)
        return self.get(job_id, principal)

    def get(self, job_id: str, principal: Principal) -> dict[str, Any]:
        row = self.c.db.one(
            "SELECT * FROM jobs WHERE id = ? AND tenant_id = ?", (job_id, principal.tenant_id)
        )
        if row is None or not self._visible(row, principal):
            raise NotFound(f"job '{job_id}' not found")
        return self._public(row)

    def list(self, principal: Principal, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.c.db.query(
            "SELECT * FROM jobs WHERE tenant_id = ? ORDER BY created_at DESC LIMIT ?",
            (principal.tenant_id, max(1, min(limit, 500))),
        )
        return [self._public(r) for r in rows if self._visible(r, principal)]

    def wait(self, job_id: str, principal: Principal, timeout: float = 30.0) -> dict[str, Any]:
        """Poll until the job finishes (tests and the CLI use this)."""
        deadline = time.monotonic() + timeout
        while True:
            job = self.get(job_id, principal)
            if job["status"] in ("succeeded", "failed") or time.monotonic() > deadline:
                return job
            time.sleep(0.02)

    def run_pending(self, limit: int = 10) -> int:
        """Polling worker: run up to `limit` queued jobs. Returns how many were run."""
        rows = self.c.db.query(
            "SELECT id FROM jobs WHERE status = 'queued' ORDER BY created_at LIMIT ?", (limit,)
        )
        n = 0
        for r in rows:
            if self.run(r["id"]):
                n += 1
        return n

    def shutdown(self, wait: bool = True) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=wait)
            self._executor = None

    # ------------------------------------------------------------------ execution

    def run(self, job_id: str) -> bool:
        """Claim and run one job with retries. Returns False when another worker already claimed it."""
        attempt = 0
        while True:
            if not self._claim(job_id):
                return attempt > 0
            attempt += 1
            row = self.c.db.one("SELECT * FROM jobs WHERE id = ?", (job_id,))
            assert row is not None
            try:
                result = self._execute(row)
            except Exception as exc:  # noqa: BLE001 - recorded on the job row
                attempts = int(row["attempts"])
                if is_retryable(exc) and attempts <= self.max_retries:
                    delay = min(self.max_delay, self.base_delay * 2 ** (attempts - 1))
                    self._set(job_id, "queued", error=f"{type(exc).__name__}: {exc}")
                    log.warning("job %s attempt %s failed, retrying in %.1fs", job_id, attempts, delay)
                    self.sleep(delay)
                    continue
                self._finish(job_id, "failed", error=_error_text(exc))
                return True
            self._finish(job_id, "succeeded", result=result)
            return True

    def _execute(self, row: dict[str, Any]) -> dict[str, Any]:
        from docthread.workers.tasks import execute

        return execute(self.c, row["kind"], loads(row["payload"], {}))

    def _dispatch(self, job_id: str) -> None:
        if self.backend == "db":
            return  # left in the jobs table for `python -m docthread.workers.worker --poll`
        if self.backend == "inline":
            self.run(job_id)
        elif self.backend == "thread":
            with self._lock:
                if self._executor is None:
                    workers = int(getattr(self.c.settings, "worker_threads", 2))
                    self._executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="docthread-job")
            self._executor.submit(self._safe_run, job_id)
        elif self.backend == "rq":
            self._rq_queue().enqueue(
                "docthread.workers.tasks.run_job",
                job_id,
                job_id=job_id,
                job_timeout=int(getattr(self.c.settings, "job_timeout_s", 1800)),
            )
        else:
            raise ValidationFailed(f"unknown queue backend '{self.backend}'")

    def _safe_run(self, job_id: str) -> None:
        try:
            self.run(job_id)
        except Exception:  # pragma: no cover - logged, never crash the pool
            log.exception("job %s crashed", job_id)

    def _rq_queue(self) -> Any:
        from redis import Redis
        from rq import Queue

        url = getattr(self.c.settings, "redis_url", None)
        if not url:
            raise ValidationFailed("DOCTHREAD_REDIS_URL is required for the rq queue backend")
        return Queue(getattr(self.c.settings, "queue_name", "docthread-ingest"), connection=Redis.from_url(url))

    # ------------------------------------------------------------------ state

    def _claim(self, job_id: str) -> bool:
        n = self.c.db.execute(
            "UPDATE jobs SET status = 'running', attempts = attempts + 1, updated_at = ?"
            " WHERE id = ? AND status = 'queued'",
            (_iso(_now()), job_id),
        )
        self._update_gauges()
        return n == 1

    def _set(self, job_id: str, status: str, *, result: Any = None, error: str | None = None) -> None:
        self.c.db.execute(
            "UPDATE jobs SET status = ?, result = ?, error = ?, updated_at = ? WHERE id = ?",
            (status, dumps(result) if result is not None else None, error, _iso(_now()), job_id),
        )
        self._update_gauges()

    def _finish(self, job_id: str, status: str, *, result: Any = None, error: str | None = None) -> None:
        self._set(job_id, status, result=result, error=error)
        try:
            from docthread.observability.metrics import INGEST_JOBS

            INGEST_JOBS.labels(status).inc()
        except Exception:  # noqa: BLE001,S110
            pass

    def _update_gauges(self) -> None:
        try:
            from docthread.observability.metrics import QUEUE_AGE, QUEUE_DEPTH

            row = self.c.db.one(
                "SELECT COUNT(*) AS n, MIN(created_at) AS oldest FROM jobs WHERE status = 'queued'"
            )
            QUEUE_DEPTH.set(int(row["n"]) if row else 0)
            oldest = row["oldest"] if row else None
            QUEUE_AGE.set((_now() - datetime.fromisoformat(oldest)).total_seconds() if oldest else 0)
        except Exception:  # noqa: BLE001,S110
            pass

    def _store_payload(self, kind: str, payload: dict[str, Any], principal: Principal) -> dict[str, Any]:
        """Keep file bytes out of the jobs table: they go to the originals store, addressed by sha256."""
        if kind == "ingest":
            data = payload.pop("data", None)
            filename = payload.get("filename")
            if not isinstance(data, bytes | bytearray) or not filename:
                raise ValidationFailed("ingest jobs need 'filename' and 'data' (bytes)")
            from docthread.ingestion import loaders
            from docthread.ingestion.pipeline import clean_source, resolve_groups

            loaders.check_size(bytes(data), getattr(self.c.settings, "max_upload_mb", 25))
            loaders.get_loader(clean_source(filename), payload.get("mime"))
            payload["groups"] = resolve_groups(principal, payload.get("groups"))
            payload["sha256"] = self.c.ingestor.save_original(principal.tenant_id, bytes(data))
        elif kind == "delete" and not payload.get("source"):
            raise ValidationFailed("delete jobs need 'source'")
        payload["principal"] = {
            "user_id": principal.user_id,
            "tenant_id": principal.tenant_id,
            "role": principal.role,
            "groups": list(principal.groups),
        }
        return payload

    @staticmethod
    def _visible(row: dict[str, Any], principal: Principal) -> bool:
        return principal.role in ("owner", "admin") or row.get("user_id") == principal.user_id

    @staticmethod
    def _public(row: dict[str, Any]) -> dict[str, Any]:
        payload = loads(row.get("payload"), {})
        summary = {k: payload[k] for k in ("filename", "source", "sources", "groups") if k in payload}
        return {
            "id": row["id"],
            "kind": row["kind"],
            "status": row["status"],
            "attempts": row["attempts"],
            "payload": summary,
            "result": loads(row.get("result")),
            "error": row.get("error"),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }


def _error_text(exc: BaseException) -> str:
    if isinstance(exc, DocThreadError):
        return f"{exc.code}: {exc.message}"
    return f"{type(exc).__name__}: {exc}"
