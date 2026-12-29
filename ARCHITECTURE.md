# DocThread architecture

One sentence: **every request carries a tenant and a request id from the edge to the answer, every search is filtered by tenant and groups inside the store, and only the ingestion worker writes the indexes.**

Pictures: [end-to-end architecture](docs/images/00-end-to-end-architecture.png) and [codebase map](docs/images/01-codebase-map.png). Module interfaces: [docs/dev/CONTRACTS.md](docs/dev/CONTRACTS.md). REST contract: [docs/dev/API_CONTRACT.md](docs/dev/API_CONTRACT.md).

## 1. System context (C4 level 1)

```mermaid
flowchart LR
  user([Employee in a tenant]) -->|web app, SDK, curl| docthread[DocThread platform]
  admin([Tenant admin]) -->|users, groups, keys, budgets| docthread
  ide([Claude Desktop / IDE]) -->|MCP, read-only tools| docthread
  docthread -->|chat + embeddings| llm[(LLM providers:\nOpenAI, Anthropic, Ollama, vLLM)]
  docthread -->|optional| web[(Web search: Tavily, DuckDuckGo)]
  idp[(Identity provider:\nKeycloak, Entra ID, Okta, Google)] -->|OIDC tokens| docthread
  docthread -->|metrics, traces, logs| obs[(Prometheus, Grafana,\nOTel collector)]
```

## 2. Containers (C4 level 2)

```mermaid
flowchart TB
  subgraph clients[Clients]
    webapp[Web app\nReact, nginx :8080]
    sdk[Python SDK]
    mcpc[MCP clients]
  end
  subgraph docthread[DocThread on Kubernetes]
    api[API\nFastAPI + LangGraph :8000]
    mcp[MCP server :8765]
    worker[Ingestion worker\nRQ]
    sched[Scheduler\nre-index, stale report]
  end
  subgraph data[Data plane]
    pg[(Postgres\ntenants, users, keys, sessions,\njobs, documents, usage, audit)]
    vec[(Vector store\nQdrant / pgvector / Chroma)]
    redis[(Redis\nqueue, cache, rate limits)]
    files[(Originals volume)]
  end
  webapp --> api
  sdk --> api
  mcpc --> mcp
  mcp --> api
  api --> pg & vec & redis
  api -->|enqueue| redis
  worker -->|only writer| vec
  worker --> pg & files
  sched --> redis
```

In mock mode the same code runs as one process with SQLite, an in-memory vector store and in-process jobs.

## 3. Components and their responsibilities

| Package | Responsibility | Writes |
|---|---|---|
| `api/` | HTTP surface, middleware (request id, logs, metrics, security headers, size limit), error mapping, SSE | nothing directly |
| `auth/` | API keys (SHA-256 hashed), JWT, OIDC, RBAC + ABAC, tenants, users, groups, audit log | auth tables, audit |
| `agents/graph.py` | The ask pipeline as a LangGraph state graph; routing to documents, SQL, web, calculator, chat, ReAct | sessions (via memory), usage |
| `retrieval/` | Query transforms, vector + BM25 hybrid with weighted RRF, rerankers, corrective RAG grading | nothing |
| `generation/` | Context building within a token budget, versioned prompts, cited structured answers, streaming | nothing |
| `guardrails/` | Input guard, retrieved-text screening, output redaction and grounding, red-team runner | nothing |
| `performance/` | Exact and semantic cache, rate limiter, budgets, model router, degraded answers | cache, usage |
| `memory/` | Server-side sessions, summaries within a budget, follow-up rewriting, user facts | sessions |
| `ingestion/` | Loaders, PII scan, chunking, embedding, delete-then-upsert | **vector store, BM25, documents** |
| `workers/` | Job queue (inline, thread, RQ, db), retries, scheduler, blue-green re-index | jobs |
| `evaluation/` | Golden set, retrieval and answer metrics, LLM judge, CI gate | reports |
| `observability/` | Prometheus metrics, JSON logs, OpenTelemetry, feedback | feedback |
| `providers/` | LLM and embedding adapters, retries, circuit breakers, fallback chain | nothing |
| `mcp_server/` | Read-only MCP tools over the same pipeline and auth | nothing |

## 4. Main path: one question

```mermaid
sequenceDiagram
  autonumber
  participant U as Client
  participant A as API
  participant Au as AuthService
  participant P as AskPipeline
  participant G as Guardrails
  participant C as Cache
  participant M as Memory
  participant R as HybridRetriever
  participant L as LLM
  U->>A: POST /v1/chat {question, stream:true}
  A->>Au: authenticate (API key / JWT / OIDC)
  Au-->>A: Principal(tenant, role, groups)
  A->>A: rate limit per principal
  A->>P: stream(question, principal, session)
  P->>P: budget check (tenant tokens + cost per day)
  P->>G: check_input (injection, jailbreak, PII)
  P->>C: get (exact, then semantic; skipped when the chat has history)
  P->>M: history within budget, rewrite follow-up
  P->>L: route (documents | sql | web | calculator | chat | agent)
  P->>R: retrieve (transform, vector + BM25, RRF, rerank)
  R-->>P: top chunks, filtered by tenant + groups inside the store
  P->>L: grade chunks (corrective RAG: retry rewrite, then web, else "I don't know")
  P->>G: screen retrieved text (indirect injection)
  P->>L: generate with answer prompt (stream tokens)
  P->>G: check_output (citations valid, grounding score, PII redaction)
  P->>C: put (grounded answers only)
  P->>M: save user + assistant messages with sources
  P-->>U: SSE meta, route, retrieval, token..., sources, done
```

## 5. Upload path

```mermaid
sequenceDiagram
  autonumber
  participant U as Client
  participant A as API
  participant Q as JobQueue
  participant W as Worker (Ingestor)
  participant S as Vector store + BM25
  U->>A: POST /v1/documents (file, groups)
  A->>A: permission documents:write, group check, size limit
  A->>Q: submit ingest job (original bytes saved)
  A-->>U: 202 {job_id}
  Q->>W: run (retries 3, backoff)
  W->>W: PII scan (redact or reject) -> load -> chunk -> embed
  W->>W: unchanged sha256? skip
  W->>S: delete old chunks of the source, upsert new ones
  W->>W: documents row, invalidate tenant cache, metrics
  U->>A: GET /v1/jobs/{id} -> succeeded
```

Nothing is written until embedding succeeds, so a failed re-ingest leaves the old version searchable.

## 6. Job state machine

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> running
  running --> succeeded
  running --> queued: transient failure, attempts < max
  running --> failed: attempts = max or permanent error
  succeeded --> [*]
  failed --> [*]
```

## 7. Data model

```mermaid
erDiagram
  TENANT ||--o{ USER : has
  TENANT ||--o{ GROUP : has
  USER }o--o{ GROUP : member_of
  TENANT ||--o{ API_KEY : issues
  TENANT ||--o{ DOCUMENT : owns
  DOCUMENT ||--o{ CHUNK : split_into
  CHUNK }o--o{ GROUP : visible_to
  USER ||--o{ SESSION : owns
  SESSION ||--o{ MESSAGE : contains
  TENANT ||--o{ JOB : runs
  TENANT ||--o{ USAGE_DAY : billed
  TENANT ||--o{ AUDIT : records
  USER ||--o{ FEEDBACK : gives
```

Chunks live in the vector store with `tenant_id`, `groups`, `source`, `page`, `section`, `content_hash`, `chunk_index`; every other entity lives in Postgres (SQLite in mock mode).

## 8. Security model

- **Authentication:** OIDC access tokens (JWKS-verified, issuer and audience checked, just-in-time users), DocThread JWTs (15 minutes), API keys (`sk_live_`, stored as SHA-256, shown once, scoped role cannot exceed the creator's, expiry, revocation).
- **Authorization:** RBAC (owner > admin > member > viewer, plus service) on every route; ABAC on data: `tenant_id` equality plus group intersection, applied inside each vector store query and BM25 search, not after.
- **AI security:** input guard (62 weighted rules incl. Hindi, Tamil, Spanish, French variants), retrieved-text screening against indirect injection, output PII and secret redaction, grounding check, read-only SQL with an allow-list and timeouts, no write tools for any model, red-team gate in CI. Mapping to OWASP LLM Top 10 (2025), NIST AI RMF and ISO/IEC 42001 is in [docs/23](docs/23-ai-sdlc-and-ai-security.md).
- **Supply chain:** pinned actions, pip-audit, bandit, gitleaks, Trivy, CodeQL, SBOM, cosign-signed images ([docs/22](docs/22-cicd.md)).
- **Platform:** non-root containers, read-only root file systems, dropped capabilities, NetworkPolicies, PDBs, secrets from Kubernetes Secrets or External Secrets.

## 9. Reliability, performance and scaling

| Concern | Mechanism |
|---|---|
| Model outages | Retry with full jitter, per-model circuit breaker, fallback chain, degraded answer instead of a 500 |
| Cost | Exact + semantic cache, per-tenant daily token and cost budgets, cheap/strong model router |
| Abuse | Token-bucket rate limit per principal (429 + Retry-After) |
| Throughput | Stateless API pods behind an HPA; workers scale on queue depth (KEDA option) |
| Re-index without downtime | Blue-green: build a new collection, then switch the alias |
| Large tenants | One collection per tenant is possible via config; filters are the default |

## 10. Observability and SLOs

Metric names are a contract in `src/docthread/observability/metrics.py`; four Grafana dashboards and the alert rules in `deploy/` are built on them.

| SLO | Target | Alert |
|---|---|---|
| Ask latency p95 | under 4 s | `DocThreadHighLatencyP95` |
| API availability | 5xx under 2% | `DocThreadHigh5xxRate` |
| Groundedness | median grounding score at least 0.5 | `DocThreadGroundingLow` |
| Freshness | oldest queued job under 10 minutes | `DocThreadQueueStale` |
| Spend | under the tenant's daily budget pace | `DocThreadCostBurnAboveBudget` |

## 11. Decisions

| Decision | Why | Revisit when |
|---|---|---|
| Filters, not a collection per tenant | One index to operate; filters pushed into the store | A tenant needs separate encryption keys or data residency |
| LangGraph for the pipeline | Explicit, testable state graph with streaming | Steps need durable checkpoints across pods |
| Fakes in mock mode | Every test runs offline in seconds | Never: live tests are marked `live` and run separately |
| One writer for indexes | No races between API and workers; simple recovery | Multi-region writes |
| SQLite in dev, Postgres in prod behind one tiny helper | Zero-setup start | The data model outgrows hand-written SQL (move to SQLAlchemy + Alembic) |

## 12. Known limits and open items

- Real providers and backends are implemented but tested with fakes; run the `live`-marked tests against your services before production.
- No sweeper yet for jobs left `running` when a pod dies (exercise in docs/17).
- Hand-written guardrail rules fit the bundled attack set; expect lower detection on new attacks and add a model-based classifier for high-risk tenants (docs/14b).
- The answer stream is a sync generator served from a thread pool; fully async streaming is an exercise in docs/06.
