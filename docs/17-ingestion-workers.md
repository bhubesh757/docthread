# 17 - Ingestion workers: jobs, retries, scheduler and blue-green re-index

Uploads return at once with a job id; a worker ingests the file in the background, retries transient failures,
and a scheduler keeps the index fresh. Rebuilding the whole index happens side by side and switches in one step.

## Where this sits

```mermaid
flowchart LR
    API[POST /v1/documents] -->|submit| JQ[JobQueue<br/>c.jobs]
    JQ -->|bytes| ORIG[(originals/&lt;tenant&gt;/&lt;sha256&gt;)]
    JQ -->|row status=queued| JOBS[(jobs table<br/>c.db)]
    JQ -->|inline / thread / rq| W[worker<br/>JobQueue.run]
    REDIS[(Redis + RQ)] --> W
    W -->|claim queued -> running| JOBS
    W --> ING[c.ingestor]
    SCH[scheduler<br/>scan_once] --> ING
    BG[blue_green_reindex] -->|build green, swap| STORE[(c.store + c.bm25)]
    ING --> STORE
```

## Why

- **APIs must answer fast.** Parsing a 200-page PDF and embedding 2,000 chunks can take a minute. Holding an HTTP
  request open that long breaks load balancers and users' patience. A job id lets the client poll.
- **Failures are normal.** Embedding APIs time out and rate-limit. A job retries with growing waits
  (exponential backoff) instead of failing the upload.
- **Scale separately.** Ingestion is CPU- and API-heavy; question answering is latency-sensitive. Workers in their
  own pods can scale on queue depth without slowing chat.
- **Indexes drift.** Files on a share change; policies get old. A scheduler re-ingests changed files and reports
  stale documents so owners can review them.

## How it works in DocThread

1. **Submit** - `docthread.workers.queue.JobQueue(c)` (`c.jobs`).
   `submit(kind, payload, principal)` with kinds `ingest`, `reindex`, `delete`:
   - checks the role (member or above) and, for `ingest`, the loader, size limit and groups *at submit time*,
     so the user gets 403/415 immediately rather than a failed job later;
   - moves the file bytes to the originals store (`Ingestor.save_original`) and keeps only `sha256` in the
     payload - the jobs table never holds file contents;
   - stores who submitted it (`principal`) so the worker acts with the same permissions;
   - inserts a row in `jobs (id, tenant_id, user_id, kind, status, attempts, payload, result, error,
     created_at, updated_at)` with `status='queued'`, then dispatches.
2. **Backends** (`DOCTHREAD_QUEUE_BACKEND`)
   - `inline`: runs immediately in the caller (tests, CLI).
   - `thread` (default): a `ThreadPoolExecutor` in the API process. Zero setup; jobs in flight are lost if the
     pod dies (the row stays `queued`/`running`; see production notes).
   - `rq`: enqueues `docthread.workers.tasks.run_job(job_id)` on Redis. Run workers with
     `python -m docthread.workers.worker`. Needs `DOCTHREAD_REDIS_URL` and a shared database (Postgres) so every pod sees
     the same jobs table and a shared data dir (or object storage) for originals.
   - `db` (constructor option): only writes the row; a polling worker (`python -m docthread.workers.worker --poll`)
     picks it up. Useful where Redis is not allowed.
3. **Run** - `JobQueue.run(job_id)` claims the job with `UPDATE ... SET status='running', attempts=attempts+1
   WHERE id=? AND status='queued'`. Only one worker can win that update, so a job never runs twice at once.
   `docthread.workers.tasks.execute` then calls `ingest_bytes`, `reindex` or `delete_source`.
4. **Retries** - on an exception, `is_retryable` decides: client errors (4xx such as `UnsupportedFile`,
   `PIIRejected`, `Forbidden`) fail at once; anything else is retried after `base_delay * 2^(attempt-1)` seconds
   (1 s, 2 s, 4 s ... capped at 60 s) up to `DOCTHREAD_JOB_MAX_RETRIES` extra attempts. The final row has
   `status='failed'` and `error` like `pii_rejected: 'a.md' contains personal data or secrets`.
5. **Read** - `get(job_id, principal)` and `list(principal)` are tenant-scoped; members see their own jobs,
   admins see the whole tenant's. Another tenant's job id returns 404, never 403, so ids cannot be probed.
6. **Metrics** - `docthread_ingest_jobs_total{status}`, `docthread_queue_depth`, `docthread_queue_oldest_job_age_seconds`.
   Alert when the oldest job is older than a few minutes: workers are down or too few.
7. **Scheduler** - `docthread.workers.scheduler.run_scheduler(c, interval_s)` calls `scan_once(c)` every interval:
   for each tenant, every document that was ingested from a path (`origin`) is re-read; if its sha256 changed
   it is re-ingested as `system:scheduler` (admin of that tenant). Missing files are reported, and
   `Ingestor.stale_sources` produces the stale-document report in the log. Run it with
   `python -m docthread.workers.scheduler --interval 3600` (or `--once` from a Kubernetes CronJob).
8. **Blue-green re-index** - `docthread.workers.bluegreen.blue_green_reindex(c, principal)` (admins):
   - creates a new ("green") store named `<collection>_<timestamp>` and a new BM25 index;
   - re-chunks and re-embeds every source of the tenant from the originals into green
     (`Ingestor.prepare` + `Ingestor.commit(..., store=green, bm25=green_bm25)`), while queries keep using the
     live ("blue") store;
   - switches: for the memory store, `c.store` and `c.bm25` are replaced under a lock (other tenants' chunks are
     copied across first); for Qdrant, `QdrantVectorStore.switch_alias` moves the alias atomically; for Chroma
     and pgvector, set `DOCTHREAD_COLLECTION` to the new name and roll the pods.
   Keep the blue collection until you have checked the green one, then delete it. Rolling back is switching
   the alias back.

## Configuration

| Setting | Default | Meaning |
|---|---|---|
| `DOCTHREAD_QUEUE_BACKEND` | `thread` | `inline`, `thread`, `rq` |
| `DOCTHREAD_JOB_MAX_RETRIES` | `3` | extra attempts after the first |
| `DOCTHREAD_REDIS_URL` | none | required for `rq` |
| `DOCTHREAD_STALE_AFTER_DAYS` | `90` | used by the stale report |
| `DOCTHREAD_DATABASE_URL` | SQLite file | use Postgres when API and workers are separate pods |
| `DOCTHREAD_WORKER_THREADS` (proposed) | `2` | thread pool size for the `thread` backend |
| `DOCTHREAD_QUEUE_NAME` (proposed) | `docthread-ingest` | RQ queue name |
| `DOCTHREAD_JOB_TIMEOUT_S` (proposed) | `1800` | RQ job timeout |

## Try it

```bash
export DOCTHREAD_DATA_DIR=/tmp/docthread-try DOCTHREAD_DATABASE_URL=sqlite:////tmp/docthread-try/docthread.db
PYTHONPATH=src python3 -m docthread.workers.worker --once
PYTHONPATH=src python3 -m docthread.workers.scheduler --once
```
Expected log lines: `INFO docthread.workers ran 0 job(s)` and
`INFO docthread.scheduler scheduler pass: 0 reindexed, 0 missing` (nothing is queued yet).

With Redis (`docker run -p 6379:6379 redis:7`):
```bash
export DOCTHREAD_QUEUE_BACKEND=rq DOCTHREAD_REDIS_URL=redis://localhost:6379/0
PYTHONPATH=src python3 -m docthread.workers.worker          # terminal 1: "starting RQ worker on redis://..."
# terminal 2: upload with the API (doc 06) and watch GET /v1/jobs/<id> go queued -> running -> succeeded
```

## Tests

```bash
python3 -m pytest tests/unit/workers -q
```
- `test_jobs_queue.py` - inline job, bytes kept out of the jobs table, submit-time validation, retries with
  backoff (1 s then 2 s), giving up after max retries, no retries for client errors, reindex/delete jobs,
  tenant and user visibility, thread backend, db backend + polling, RQ with fakeredis, metrics.
- `test_jobs_maintenance.py` - polling worker, `worker.main(["--once"])`, scheduler re-ingest of a changed file,
  missing-file and stale reports, error resilience, blue-green swap with another tenant preserved.

## Production notes

- **Stuck jobs**: a pod killed mid-job leaves the row `running`. Add a sweeper that re-queues `running` jobs
  whose `updated_at` is older than the job timeout (exercise below).
- **Backoff vs polling workers**: during the backoff wait the row is `queued`, so a polling worker may pick it up
  earlier. That is harmless (claims are atomic) but shortens the wait.
- **Idempotency**: re-running an ingest job is safe - same sha256 is skipped, a new one replaces old chunks.
- **Shared storage**: with RQ, API and workers must share the database and the originals directory (a
  ReadWriteMany volume or object storage). Otherwise the worker cannot find the uploaded bytes.
- **Back-pressure**: scale workers on `docthread_queue_depth` (KEDA has a Redis/Prometheus scaler) and cap upload
  rate per tenant.
- **Blue-green** needs roughly twice the index storage while both copies exist, and new writes during the build
  go to blue only - pause uploads or re-run the build for sources changed meanwhile.

## Build on it

- [ ] Add a sweeper to `scheduler.scan_once` that re-queues jobs stuck in `running` for over 30 minutes.
- [ ] Add a `priority` column so small files are not stuck behind a 500-page PDF.
- [ ] Write a Kubernetes CronJob manifest that runs `python -m docthread.workers.scheduler --once` nightly.
- [ ] Add a "cancel job" endpoint that marks a queued job `cancelled` and makes `run` skip it.

## Course mapping

Covers the **ingestion workers** branch of the DocuMind course (krishnaik06/AIsystemdesign): asynchronous
ingestion with a queue and workers, retries, scheduled re-indexing and safe re-index rollouts.
