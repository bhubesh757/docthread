# 06 - REST API: FastAPI app, auth, errors, streaming and every endpoint

DocThread's HTTP API (`/v1`) is how the web app, the Python SDK, scripts and other services use the platform: upload
documents, ask questions with citations (as JSON or a live token stream), manage users and keys, and read the admin
dashboard. Interactive reference: start the server and open `http://localhost:8000/docs`.

## Where this sits

```mermaid
flowchart LR
    W[web app /app] --> MW
    SDK[Python SDK / curl] --> MW
    MCPC[MCP clients] --> MCP[/mcp optional/]
    subgraph API[FastAPI app - src/docthread/api]
      MW[middleware<br/>request id, access log, metrics,<br/>security headers, CORS, body limit, gzip]
      MW --> DEP[deps.py<br/>get_principal, require_permission, rate limit]
      DEP --> R[routers/*<br/>auth tenants users groups api-keys documents jobs<br/>search chat sessions feedback eval admin prompts info health]
      R --> ERR[errors.py<br/>one error body]
    end
    MCP --> DEP
    R --> C[(container c<br/>auth, ingestor, jobs, retriever,<br/>pipeline, sessions, feedback, budgets)]
```

## Why

- One HTTP contract (`docs/dev/API_CONTRACT.md`) lets three clients (web, SDK, MCP) share the same server without
  special cases.
- The API layer is thin on purpose: it checks who you are and what you may do, validates input, and calls the
  container. Business rules (tenant filter, group visibility, budgets, guardrails) live in the components, so the
  CLI and MCP server get exactly the same behaviour.
- Operators need the same three things from every request: a request id to search logs, a metric to alert on,
  and an error body they can parse. Middleware gives all three to every route automatically.

## How it works in DocThread

1. **App factory** - `create_app(container=None)` in `src/docthread/api/app.py` builds the FastAPI app. Without an
   argument it uses `docthread.container.get_container()`. Tests pass a container with fakes. It calls
   `configure_logging(settings)`, installs the error handlers, includes every router, mounts the MCP endpoint
   when `DOCTHREAD_MCP_HTTP_ENABLED=true`, serves the web app, adds middleware and calls `setup_tracing(settings, app)`.
2. **Lifespan** - `lifespan()` runs once at start-up: `warm(c)` opens the database and vector store and calls
   `c.auth.ensure_bootstrap()`, which makes `DOCTHREAD_BOOTSTRAP_ADMIN_KEY` work as the owner of tenant `default`.
   If the MCP endpoint is mounted, its session manager runs inside the same lifespan.
3. **Middleware** (`src/docthread/api/middleware.py`, pure ASGI so streaming keeps working):
   - `RequestContextMiddleware` reads `X-Request-ID` (letters, digits, `.-_`, at most 64 characters) or makes
     `req_<20 hex>`, stores it in `docthread.observability.context.request_id_var`, and returns it on every response.
     It adds security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
     `Referrer-Policy: no-referrer`, `Permissions-Policy`, HSTS outside `env=dev`) and a Content-Security-Policy
     chosen by `csp_for(path)`: `default-src 'none'` for the JSON API, a relaxed one for `/docs`, and a
     `'self'`-only one for the web app. It writes one structured access-log line and the Prometheus metrics
     `docthread_http_requests_total{method,route,status}` and `docthread_http_request_duration_seconds{route}`. The `route`
     label is the template (`/v1/sessions/{session_id}`), never the raw path, so metrics do not explode with ids.
     It is also the last line of defence: an unexpected exception becomes a 500 error body, never a stack trace.
   - `BodyLimitMiddleware` refuses bodies above `DOCTHREAD_MAX_UPLOAD_MB` (+64 KB for form overhead) with 413, using
     `Content-Length` and by counting streamed chunks.
   - `CORSMiddleware` allows only `DOCTHREAD_CORS_ORIGINS`; `GZipMiddleware` compresses JSON over 1 KB (SSE is never
     compressed).
4. **Who is calling** - `get_principal()` in `src/docthread/api/deps.py` passes `Authorization` and `X-API-Key` to
   `c.auth.authenticate(...)`, which accepts an API key (`sk_live_...`), a DocThread JWT or an OIDC token and returns a
   `Principal(user_id, tenant_id, role, groups, auth_method)`. With `DOCTHREAD_AUTH_ENABLED=false` it returns
   `c.auth.dev_principal()` (local demos only). The tenant and user go into the log context vars.
5. **What they may do** - `require_permission("chat:ask")` is a dependency factory. It calls
   `docthread.auth.rbac.require(principal, permission)` (403 `forbidden` if the role lacks it) and then
   `c.rate_limiter.hit(f"{tenant}:{user}")` (429 `rate_limited` with `Retry-After`). `authenticated` is the same
   without a permission, for routes where `AuthService` checks ownership itself (API keys, groups list).
6. **Errors** - `install_error_handlers()` in `src/docthread/api/errors.py` maps `DocThreadError` subclasses
   (`NotFound` 404, `Forbidden` 403, `RateLimited`/`BudgetExceeded` 429, `GuardrailBlocked` 400,
   `UnsupportedFile` 415, `ProviderError` 502, ...), FastAPI validation errors (422 `validation_failed` with
   `details.errors[].loc/msg/type`) and HTTP errors (404 `not_found`, 405 ...) to one body:
   `{"error": {"code", "message", "details", "request_id"}}`.
7. **Routers** (`src/docthread/api/routers/*.py`) - each file is one resource, documented with `summary`,
   `response_model` and examples so `/docs` is a usable reference. Important ones:
   - `documents.py`: multipart upload. `?sync=true` calls `c.ingestor.ingest_bytes(...)` and returns the
     `IngestResult` (201). Otherwise `c.jobs.submit("ingest", {"filename", "data", "groups", "metadata", "mime"})`
     returns 202 with a `job_id`; the queue moves the bytes to the originals store so only a hash sits in the jobs
     table. Sources may contain `/`, so routes use `{source:path}`.
   - `search.py`: `run_search()` runs the input guard, builds `c.search_filter(principal, **filters)` (tenant and
     groups always applied) and calls `c.retriever.retrieve(...)`. The MCP server reuses this function.
   - `chat.py`: `c.pipeline.ask(...)` for JSON; when `stream: true` or `Accept: text/event-stream`, `sse_response()`
     in `src/docthread/api/sse.py` turns `c.pipeline.stream(...)` events into `event: <name>\ndata: <json>\n\n`. The
     sync generator runs in a thread pool, the loop stops when the client disconnects, and a failure mid-stream
     becomes one `error` event without internals.
   - `admin.py`: `build_stats()` combines `c.ingestor`/`c.store.list_sources`, `c.budgets.usage_summary(tenant, days)`,
     `c.feedback.counts(tenant)`, cache hit rate and guardrail blocks from the Prometheus counters; `/audit` reads
     `c.auth.list_audit(...)`.
   - `health.py`: `/healthz` (always ok), `/readyz` (`c.db.ping()`, `c.store.health()`, queue health if it has one;
     503 when anything fails), `/metrics` (Prometheus text).
8. **Web app** - `mount_web(app, settings.web_dist or "web/dist")` in `src/docthread/api/web.py`: if `index.html`
   exists, `/` redirects to `/app/`, files are served from `/app/...` (assets cached for a year) and every other
   `/app/...` path returns `index.html` (single-page-app fallback). Paths are resolved and must stay inside the
   folder, so `/app/../secret` cannot escape.
9. **Feedback** - `FeedbackStore(c)` in `src/docthread/observability/feedback.py` creates table `feedback` and
   increments `docthread_feedback_total{rating}` on each `record()`.

## Endpoints with examples

Set these once (the bootstrap key is the platform operator's key, see Configuration):

```bash
export API=http://localhost:8000
export BOOT=sk_live_EXAMPLE_ONLY_not_a_real_key_000
```

### Health and info (no auth)

```bash
curl -s $API/healthz
# {"status":"ok","checks":{}}
curl -s $API/readyz
# {"status":"ok","checks":{"database":{"ok":true},"vector_store":{"ok":true,"backend":"memory","chunks":6}}}
curl -s $API/v1/info
# {"name":"docthread","version":"1.0.0","mode":"mock","llm":"fake:gpt-4o-mini","embedder":"hash:384",
#  "vector_store":"memory","features":{"auth":true,"oidc":false,"guardrails":true,"cache":true,...}}
curl -s $API/metrics | grep docthread_http_requests_total | head -3
```

### Tenants (platform operator)

```bash
curl -s -X POST $API/v1/tenants -H "Authorization: Bearer $BOOT" -H 'Content-Type: application/json' \
  -d '{"name":"Brightvale Energy","admin_email":"ops@brightvale.example"}'
```
```json
{"tenant": {"id": "t_c0b50aec2c084a75b530", "name": "Brightvale Energy", "settings": {}, "disabled": false,
            "created_at": "2026-12-28T11:16:35.023030+00:00"},
 "owner_api_key": "sk_live_EXAMPLE_ONLY_not_a_real_key_000"}
```
The owner key is shown once. Any other caller gets 403 `forbidden`. `GET /v1/tenants/current` returns your tenant.

```bash
export KEY=sk_live_EXAMPLE_ONLY_not_a_real_key_000   # the owner key you just got
```

### Auth

```bash
curl -s $API/v1/auth/me -H "Authorization: Bearer $KEY"
# {"user_id":"u_a032...","tenant_id":"t_c0b5...","role":"owner","groups":[],"auth_method":"api_key",
#  "permissions":["admin:read","audit:read","chat:ask","documents:delete",...]}
curl -s -X POST $API/v1/auth/token -H 'Content-Type: application/json' -d "{\"api_key\":\"$KEY\"}"
# {"access_token":"eyJhbGciOiJIUzI1NiIs...","token_type":"bearer","expires_in":900}
```
Browsers should keep the 15-minute JWT in memory instead of the long-lived key. `X-API-Key: $KEY` also works.

### Users, groups, API keys

```bash
curl -s -X POST $API/v1/users -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"email":"crew.lead@brightvale.example","role":"member","groups":["field-crew"]}'
# {"id":"u_c55a...","email":"crew.lead@brightvale.example","role":"member","groups":["field-crew"],
#  "tenant_id":"t_c0b5...","disabled":false,"auth_source":"local",...}
curl -s -X PATCH $API/v1/users/u_c55a... -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"role":"viewer"}'
curl -s -X DELETE $API/v1/users/u_c55a... -H "Authorization: Bearer $KEY" -o /dev/null -w '%{http_code}\n'  # 204
curl -s -X POST $API/v1/groups -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"name":"billing-team","description":"Billing analysts"}'
# {"name":"billing-team","description":"Billing analysts","id":"g_321b...","members":0,...}
curl -s -X POST $API/v1/api-keys -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"name":"crew-laptop","role":"member","groups":["field-crew"],"expires_in_days":90}'
# {"id":"key_a617...","name":"crew-laptop","prefix":"sk_live_5dXR","key":"sk_live_5dXRtz_...","role":"member",
#  "groups":["field-crew"],"expires_at":"2027-03-28T...","revoked_at":null,...}
curl -s -X DELETE $API/v1/api-keys/key_a617... -H "Authorization: Bearer $KEY" -w '%{http_code}\n'   # 204
```
`DELETE /v1/users/{id}` is a soft delete (disabled, keys revoked, audit kept). A key can never have more power
than the person who creates it.

### Documents and jobs

```bash
curl -s -X POST "$API/v1/documents?sync=true" -H "Authorization: Bearer $KEY" \
  -F file=@data/sample/docs/billing-policy.md -F groups=public
```
```json
{"source": "billing-policy.md", "chunks": 1, "skipped": false, "pii_found": {}, "pii_action": "none",
 "file_type": "md", "content_hash": "d093c360...", "warnings": []}
```
```bash
curl -s -X POST "$API/v1/documents?sync=true" -H "Authorization: Bearer $KEY" \
  -F file=@data/sample/docs/field-crew-safety.md -F groups=field-crew
curl -s -X POST $API/v1/documents -H "Authorization: Bearer $KEY" -F file=@notes.md   # background job
# {"job_id":"job_c49c...","source":"notes.md","status":"queued"}
curl -s $API/v1/jobs/job_c49c... -H "Authorization: Bearer $KEY"
# {"id":"job_c49c...","kind":"ingest","status":"succeeded","attempts":1,"result":{"source":"notes.md",...},...}
curl -s $API/v1/documents -H "Authorization: Bearer $KEY"
# [{"source":"billing-policy.md","chunks":1,"groups":["public"],"file_type":"md","content_hash":"d093...",
#   "ingested_at":"2026-12-28T11:16:35+00:00",...}, ...]
curl -s "$API/v1/documents/billing-policy.md?include_chunks=true" -H "Authorization: Bearer $KEY"
curl -s -X POST $API/v1/documents/reindex -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"sources":["billing-policy.md"]}'
curl -s $API/v1/documents/stale -H "Authorization: Bearer $KEY"
curl -s -X DELETE $API/v1/documents/billing-policy.md -H "Authorization: Bearer $KEY" -w '%{http_code}\n'  # 204
```
Uploading the same bytes again returns `"skipped": true`. A member can only label a document with groups they
belong to.

### Search

```bash
curl -s -X POST $API/v1/search -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"query":"late fee","top_k":2,"filters":{"file_types":["md"]}}'
```
```json
{"results": [{"chunk_id": "c_31bf80f43bb7", "source": "billing-policy.md", "label": "billing-policy.md",
              "text": "# Brightvale Energy billing policy ...", "score": 1.0, "retriever": "bm25+vector",
              "metadata": {"file_type": "md", "groups": ["public"], "content_hash": "d093...", "chunk_index": 0}}],
 "queries": ["late fee"], "latency_ms": 4.1}
```

### Chat (JSON)

```bash
curl -s -X POST $API/v1/chat -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"question":"How much is the late fee?"}'
```
```json
{"answer": "A late fee of 2% of the unpaid balance is charged ... [c_31bf80f43bb7] The late fee is capped at 25 dollars per bill. [c_31bf80f43bb7]",
 "citations": [{"chunk_id": "c_31bf80f43bb7", "source": "billing-policy.md", "label": "billing-policy.md",
                "quote": "# Brightvale Energy billing policy ...", "score": 0.8167}],
 "confidence": 0.8, "route": "documents", "grounded": true, "grounding_score": 1.0, "cached": false,
 "refused": false, "usage": {"prompt_tokens": 1533, "completion_tokens": 164, "cost_usd": 0.0, "model": "fake"},
 "request_id": "req_cee90eb6be094fc593ec", "session_id": "ses_184720a02d904ed2bc4b",
 "trace": [{"step": "start", "ms": 0.08}, {"step": "budget", "ms": 1.51}, "..."], "latency_ms": 38.2}
```
Pass the returned `session_id` back to ask a follow-up. `options` can set `top_k`, `route`, `prompt`,
`transform` and `web`.

### Chat (streaming, Server-Sent Events)

```bash
curl -N -s -X POST $API/v1/chat -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"question":"When are bills due?","stream":true}'
```
```text
event: meta
data: {"request_id": "req_3537...", "session_id": "ses_c7ce..."}

event: route
data: {"route": "documents", "reason": "question about internal knowledge"}

event: retrieval
data: {"count": 2, "queries": ["When are bills due?"]}

event: token
data: {"text": "Bills "}

... more token events ...

event: sources
data: {"citations": [{"chunk_id": "c_31bf80f43bb7", "source": "billing-policy.md", ...}]}

event: done
data: {"answer": "...", "citations": [...], "request_id": "req_3537...", ...}
```
On failure the stream ends with `event: error` and `{"code": "...", "message": "..."}`. `curl -N` turns off
buffering so you see tokens as they arrive.

### Sessions

```bash
curl -s -X POST $API/v1/sessions -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"title":"Billing questions"}'
# {"id":"ses_ef43...","title":"Billing questions","created_at":"...","updated_at":"...","message_count":0}
curl -s $API/v1/sessions -H "Authorization: Bearer $KEY"
curl -s $API/v1/sessions/ses_ef43... -H "Authorization: Bearer $KEY"   # adds "messages": [...]
curl -s -X DELETE $API/v1/sessions/ses_ef43... -H "Authorization: Bearer $KEY" -w '%{http_code}\n'   # 204
```
Someone else's session is a 404, never a 403, so ids cannot be probed.

### Feedback, evaluation, admin, prompts

```bash
curl -s -X POST $API/v1/feedback -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"request_id":"req_cee90eb6be094fc593ec","rating":"up","comment":"Cited the right clause"}'
# {"id":"fb_ff9f...","request_id":"req_cee90eb6be094fc593ec","rating":"up","created_at":"..."}
curl -s -X POST $API/v1/eval/run -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"dataset":"golden"}'           # admin; returns the full report (summary, by_tag, items)
curl -s $API/v1/eval/runs -H "Authorization: Bearer $KEY"
curl -s "$API/v1/admin/stats?days=7" -H "Authorization: Bearer $KEY"
```
```json
{"documents": 6, "chunks": 6, "sessions": 3, "requests_24h": 2, "tokens_24h": 3275, "cost_24h": 0.0,
 "cache_hit_rate": 0.0, "guard_blocks_24h": 0, "feedback": {"up": 1, "down": 0},
 "by_day": [{"day": "2026-12-27", "tokens": 0, "cost_usd": 0.0, "requests": 0},
            {"day": "2026-12-28", "tokens": 3275, "cost_usd": 0.0, "requests": 2}],
 "budget": {"tenant_id": "t_c0b5...", "limits": {...}, "today": {...}, "today_share": {...}, "totals": {...}}}
```
```bash
curl -s "$API/v1/admin/audit?limit=2&action=document.upload" -H "Authorization: Bearer $KEY"
# [{"id":12,"tenant_id":"t_c0b5...","user_id":"u_a032...","action":"document.upload","target":"faq.md",
#   "details":{"sync":false,"job_id":"job_c49c..."},"request_id":"req_...","created_at":"..."}]
curl -s $API/v1/prompts -H "Authorization: Bearer $KEY"
```

### Errors

```bash
curl -s -X POST $API/v1/chat -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' -d '{"question":""}'
```
```json
{"error": {"code": "validation_failed", "message": "Request validation failed",
           "details": {"errors": [{"loc": ["body", "question"], "msg": "String should have at least 1 character",
                                   "type": "string_too_short"}]},
           "request_id": "req_9b1f..."}}
```
| Status | code | When |
|---|---|---|
| 400 | `guardrail_blocked` | prompt injection or other blocked input |
| 401 | `unauthorized` | missing, wrong, expired or revoked credentials (`WWW-Authenticate: Bearer`) |
| 403 | `forbidden` | your role lacks the permission |
| 404 | `not_found` | missing, or not visible to you (other tenant, other group, other user's session) |
| 413 | `payload_too_large` | body over `DOCTHREAD_MAX_UPLOAD_MB` |
| 415 | `unsupported_file` | no loader for that file type |
| 422 | `validation_failed` / `pii_rejected` | bad input / PII with `DOCTHREAD_PII_POLICY=reject` |
| 429 | `rate_limited` / `budget_exceeded` | per-user rate or tenant daily budget; read `Retry-After` |
| 500 | `internal_error` | a bug; the log line with the same `request_id` has the details |
| 502/503 | `provider_error` / `circuit_open` | the LLM provider failed or is being avoided |

## Configuration

| Setting | Default | What it does |
|---|---|---|
| `DOCTHREAD_AUTH_ENABLED` | `true` | `false` makes every request the dev owner of tenant `default` (local demos only) |
| `DOCTHREAD_BOOTSTRAP_ADMIN_KEY` | unset | platform operator key (`sk_live_` + 24 or more characters); owner of tenant `default`, may create tenants |
| `DOCTHREAD_JWT_SECRET`, `DOCTHREAD_JWT_TTL_S` | weak default, `900` | signing key and lifetime for `/v1/auth/token` JWTs (refused in prod if weak) |
| `DOCTHREAD_CORS_ORIGINS` | `["http://localhost:5173","http://localhost:8000"]` | browser origins allowed to call the API |
| `DOCTHREAD_MAX_UPLOAD_MB` | `25` | largest accepted request body |
| `DOCTHREAD_RATE_LIMIT_PER_MINUTE` | `60` | per user, enforced by `c.rate_limiter` |
| `DOCTHREAD_LOG_LEVEL`, `DOCTHREAD_LOG_JSON` | `INFO`, `true` | log level and JSON vs text lines |
| `DOCTHREAD_OTEL_ENDPOINT` | unset | OTLP/HTTP collector, e.g. `http://otel-collector:4318`, turns on tracing |
| `DOCTHREAD_WEB_DIST` | `web/dist` | built web app to serve at `/app` (proposed setting) |
| `DOCTHREAD_MCP_HTTP_ENABLED` | `false` | also serve the MCP server at `/mcp` (proposed setting, see doc 20) |
| `DOCTHREAD_ENV` | `dev` | HSTS header is sent in every env except `dev` |

## Try it

```bash
cd /home/user/docthread
pip install -e '.[dev]'
export DOCTHREAD_BOOTSTRAP_ADMIN_KEY=sk_live_EXAMPLE_ONLY_not_a_real_key_000
docthread seed-demo            # demo SQL db + the 5 sample docs in tenant "default"
docthread serve                # http://127.0.0.1:8000/docs
```
Expected: `docthread seed-demo` prints one line per sample file (`billing-policy.md: 5 chunks`) and
`Seeded tenant 'default' with 16 chunks from data/sample/docs` (with the bootstrap key set, the key itself is the
tenant owner, so no extra key is printed); `docthread serve` logs a JSON line `"message": "docthread api ready"`.
Then `curl -s localhost:8000/v1/chat -H "Authorization: Bearer $DOCTHREAD_BOOTSTRAP_ADMIN_KEY" -H 'Content-Type:
application/json' -d '{"question":"How much is the late fee?"}'` returns an answer citing `billing-policy.md`.

## Tests

```bash
python3 -m pytest tests/unit/api -q                       # 56 tests, stubbed components, about 3 s
python3 -m pytest tests/integration -m integration -q     # 11 tests, real components end to end
```
- `tests/unit/api/conftest.py` holds the stubs (`StubAuth`, `StubPipeline`, `StubRetriever`, `StubIngestor`, ...).
- `test_api_platform.py`: probes, request ids, security headers, CORS, 401/403/413/422/429/500 bodies, OpenAPI
  completeness, SPA fallback and path traversal.
- `test_api_routes.py`: every router, SSE order and error event, tenant and group isolation.
- `test_api_observability.py`: JSON logs, redaction, feedback store.
- `tests/integration/test_end_to_end.py`: bootstrap key -> tenant -> keys -> upload sample docs -> cited answer ->
  stream -> second tenant sees nothing -> `field-crew-safety.md` hidden from non-crew -> feedback -> stats -> MCP.

## Production notes

- **Run behind TLS.** The app sets HSTS, but TLS terminates at the ingress or load balancer. Set
  `FORWARDED_ALLOW_IPS` to the proxy's address so client IPs in logs are real.
- **Workers**: `docthread serve --workers 4` runs several processes. Then the rate limiter and sessions must be shared
  (`DOCTHREAD_REDIS_URL`, `DOCTHREAD_SESSION_STORE=redis`), and the vector store must be a server (Qdrant, pgvector).
- **Timeouts**: streaming responses stay open for the whole answer. Set the proxy read timeout above
  `DOCTHREAD_LLM_TIMEOUT_S` (nginx `proxy_read_timeout 120s; proxy_buffering off;`).
- **Never log secrets**: the logging filter redacts `sk_live_...`, bearer tokens, JWTs and `password=`-style values,
  but do not put secrets in messages on purpose either.
- **Errors**: 500 bodies say only "Internal server error". Find the cause by searching logs for the `request_id`.
- **Limits**: uploads are read into memory (max `DOCTHREAD_MAX_UPLOAD_MB`). For very large files, use the CLI or a
  worker reading from object storage.
- **`/metrics` is unauthenticated**: expose it only inside the cluster (a separate Service or a NetworkPolicy).
- **Docs pages** load Swagger UI from a CDN; if your browsers cannot reach it, disable `/docs` at the ingress.

## Build on it

- [ ] Add `GET /v1/documents/{source}/download` that streams the stored original back (check `documents:read`
      and group visibility first).
- [ ] Add an `Idempotency-Key` header to `POST /v1/documents` so a retried upload returns the first job.
- [ ] Add a per-route rate limit (for example 10 uploads per minute) by passing a `limit` to
      `c.rate_limiter.hit(key, limit=...)` in a new dependency.
- [ ] Add a `tenant` label to `docthread_http_requests_total` only for your top tenants, and explain why unbounded
      labels are dangerous.

## Course mapping

Covers the "API" branch (FastAPI service, request/response models, streaming) and parts of "observability"
(request ids, structured logs, metrics) of the DocuMind course by krishnaik06 (AIsystemdesign). DocThread adds
multi-tenant auth, RBAC dependencies, one error contract, SSE with disconnect handling, security headers and
the SPA mount.
