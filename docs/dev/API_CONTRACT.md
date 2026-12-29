# REST API contract (v1)

Shared by the server (`src/docthread/api`), the Python SDK (`sdk/python/docthread_sdk`) and the web app (`web/`).
Base path `/v1`. JSON everywhere except uploads (multipart) and streaming (Server-Sent Events).

## Auth
- `Authorization: Bearer <token>` where token is a DocThread JWT, an OIDC access token (when `DOCTHREAD_OIDC_*` is set), or an API key (`sk_live_...`).
- `X-API-Key: sk_live_...` also accepted.
- `POST /v1/auth/token` `{ "api_key": "sk_live_..." }` -> `{ "access_token", "token_type": "bearer", "expires_in" }`
- `GET /v1/auth/me` -> `{ "user_id", "tenant_id", "role", "groups", "auth_method", "permissions": [...] }`
- Roles: `owner` > `admin` > `member` > `viewer`. Permissions listed in `src/docthread/auth/rbac.py`.

## Error body (every non-2xx)
```json
{ "error": { "code": "rate_limited", "message": "...", "details": {}, "request_id": "req_..." } }
```
429 responses carry `Retry-After`. Every response carries `X-Request-ID`.

## Tenants, users, groups, keys (admin)
| Method | Path | Body / notes | Returns |
|---|---|---|---|
| POST | /v1/tenants | `{name, admin_email}` (platform bootstrap key only) | `{tenant, owner_api_key}` |
| GET | /v1/tenants/current | | `{id, name, created_at, settings}` |
| GET/POST | /v1/users | POST `{email, role, groups}` | user |
| PATCH/DELETE | /v1/users/{id} | PATCH `{role?, groups?, disabled?}` | user / 204 |
| GET/POST | /v1/groups | POST `{name, description}` | group |
| GET/POST | /v1/api-keys | POST `{name, role?, groups?, expires_in_days?}` | POST returns `{id, name, prefix, key}` (key shown once) |
| DELETE | /v1/api-keys/{id} | | 204 |

## Documents and jobs
| Method | Path | Notes |
|---|---|---|
| POST | /v1/documents | multipart `file`, form `groups` (comma list), `metadata` (JSON string), query `sync=true` to ingest inline. 202 `{job_id, source, status}` or 201 `IngestResult` |
| GET | /v1/documents | `[{source, chunks, groups, file_type, content_hash, ingested_at}]` (only sources the caller can see) |
| GET | /v1/documents/{source} | one source with its chunks (`?include_chunks=true`) |
| DELETE | /v1/documents/{source} | deletes chunks from vector store + BM25, 204 |
| POST | /v1/documents/reindex | `{sources?: [...]}` -> job |
| GET | /v1/documents/stale | sources older than `DOCTHREAD_STALE_AFTER_DAYS` |
| GET | /v1/jobs, /v1/jobs/{id} | `{id, kind, status: queued|running|succeeded|failed, attempts, result, error, created_at, updated_at}` |

`IngestResult`: `{source, chunks, skipped (unchanged hash), pii_found: {type: count}, pii_action, file_type, content_hash, warnings}`

## Search and chat
`POST /v1/search` `{query, top_k?, transform?, filters?: {sources?, file_types?, page_min?, page_max?}}`
-> `{results: [{chunk_id, source, label, text, score, retriever, metadata}], queries: [...], latency_ms}`

`POST /v1/chat` `{question, session_id?, stream?: false, options?: {top_k?, route?, prompt?, transform?, web?}}`
- non-stream -> `Answer`: `{answer, citations: [{chunk_id, source, label, quote, score}], confidence, route, grounded, grounding_score, cached, refused, usage: {prompt_tokens, completion_tokens, cost_usd, model}, request_id, session_id, trace, latency_ms}`
- `stream: true` (or `Accept: text/event-stream`) -> SSE events in order:
  `meta {request_id, session_id}` -> `route {route, reason}` -> `retrieval {count, queries}` -> `token {text}`* -> `sources {citations}` -> `done {Answer}`; on failure `error {code, message}`.
  Each event is `event: <name>\ndata: <json>\n\n`.

## Sessions (server-side memory)
| Method | Path | Returns |
|---|---|---|
| POST | /v1/sessions | `{id, title, created_at, updated_at, message_count}` |
| GET | /v1/sessions | list for the caller |
| GET | /v1/sessions/{id} | session + `messages: [{role, content, sources, request_id, created_at}]` |
| DELETE | /v1/sessions/{id} | 204 |

## Feedback, evaluation, admin, ops
| Method | Path | Notes |
|---|---|---|
| POST | /v1/feedback | `{request_id, rating: "up"|"down", comment?}` |
| POST | /v1/eval/run | admin; `{dataset?: "golden"}` -> eval report |
| GET | /v1/eval/runs | past reports |
| GET | /v1/admin/stats | `{documents, chunks, sessions, requests_24h, tokens_24h, cost_24h, cache_hit_rate, guard_blocks_24h, feedback: {up, down}, by_day: [...]}` |
| GET | /v1/admin/audit | audit log (who did what) |
| GET | /v1/prompts | prompt registry |
| GET | /v1/info | `{name, version, mode, llm, embedder, vector_store, features}` (no auth) |
| GET | /healthz, /readyz, /metrics | probes (no auth); /metrics is Prometheus text |
