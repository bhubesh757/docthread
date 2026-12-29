# 00 - Overview: what DocThread is and how the course maps to it

DocThread is a production-grade RAG platform. It answers questions from a company's own documents and data, cites the passage behind every sentence, says "I don't know" when the evidence is weak, and keeps each tenant's and group's data apart.

## Where this sits

```mermaid
flowchart LR
  subgraph INGEST
    F[files] --> L[load] --> P[PII scan] --> C[chunk + metadata] --> E[embed] --> V[(vector store + BM25)]
  end
  subgraph ASK
    U[user] --> A[auth] --> G[input guard] --> K[cache] --> R{route}
    R -->|chat| CH[chat]
    R -->|sql| SQL[read-only SQL]
    R -->|web| W[web search]
    R -->|documents| D[rewrite -> hybrid search -> rerank -> grade]
    D --> GEN[generate]
    SQL --> GEN
    W --> GEN
    GEN --> O[citation + output checks] --> S[streamed answer]
  end
  V -. filtered by tenant and groups .-> D
```

## Why one product instead of 17 branches

The course builds RAG in steps, each branch adding one idea. A company needs all of them at once, behind one login, with one way to deploy, monitor and test. DocThread keeps every idea from the course, puts each in its own package with a clear contract, and adds what production needs: SDK, MCP server, Kubernetes deployment, AI security, monitoring and CI/CD.

## Feature map: course branches to DocThread

| Branch | Course feature | In DocThread | Guide |
|---|---|---|---|
| 01 | Load, chunk, embed, store, retrieve, generate; router; CLI + UI | `ingestion/`, `retrieval/`, `generation/`, `agents/graph.py`, `cli.py`, `web/` | [01](01-basic-rag.md) |
| 02 | Loader registry, chunking strategies, metadata, citations, chunking comparison | `ingestion/loaders.py`, `chunking.py`, `scripts/compare_chunking.py` | [02](02-ingestion.md) |
| 03 | ANN, Chroma or Qdrant by config, metadata filters | `vectorstores/` (memory, chroma, qdrant, pgvector) | [03](03-vector-databases.md) |
| 04 | Hybrid + RRF, rerankers, rewrite / multi-query / HyDE / decompose, parent docs | `retrieval/hybrid.py`, `transforms.py`, `rerank.py` | [04](04-advanced-retrieval.md) |
| 05 | Versioned YAML prompts, structured output, checked citations, IDK, streaming | `prompts/templates/`, `generation/answerer.py` | [05](05-generation.md) |
| 06 | FastAPI, streaming, schemas, DI, errors, health, request ids, API key | `api/` | [06](06-api.md) |
| 07 | Thin UI over the API, streaming, uploads, failures | `web/` (React) | [07](07-web-ui.md) |
| 08 | Sessions in SQLite / Redis / Postgres, summaries, follow-up rewrite | `memory/` | [08](08-memory.md) |
| 09 | Routing to docs / DB / web / chat, corrective RAG, ReAct, read-only text-to-SQL | `agents/`, `retrieval/grading.py` | [09](09-agentic-rag.md) |
| 10 | PDF tables, image descriptions, CSV as SQL, GraphRAG concepts | `multimodal/` | [10](10-multimodal.md) |
| 11 | Hashed API keys, JWT, roles, groups, tenant filter inside search | `auth/`, `core/models.py SearchFilter` | [11](11-multi-tenant-auth.md) |
| 12 | Golden + synthetic data, retrieval and answer metrics, judge, RAGAS, CI gate | `evaluation/`, `data/eval/` | [12](12-evaluation.md) |
| 13 | Fakes; unit, integration, live, property, snapshot, contract tests; CI | `tests/`, `.github/workflows/ci.yml` | [13](13-testing.md) |
| 14 | OWASP LLM Top 10, input guard, retrieved-text screening, redaction, grounding, attack set | `guardrails/`, `security/attacks/` | [14](14-guardrails-ai-security.md) |
| 14b | NeMo Guardrails option and comparison | `guardrails/nemo.py` | [14b](14b-guardrails-frameworks.md) |
| 15 | Time / token / cost tracking, exact + semantic cache, model routing, budgets | `performance/`, `providers/llm.py PRICES` | [15](15-performance.md) |
| 16 | Structured logs, tracing, metrics, dashboards, alerts, feedback | `observability/`, `deploy/grafana`, `deploy/prometheus` | [16](16-observability-grafana.md) |
| 17 | Incremental indexing, deletes, re-indexing, Redis jobs, RQ workers, retries | `workers/`, `ingestion/pipeline.py` | [17](17-ingestion-workers.md) |
| 18 | Retries with backoff, timeouts, circuit breakers, fallback models, graceful degradation | `providers/reliability.py`, `providers/llm.py`, `performance/degrade.py` | [18](18-reliability.md) |

## Your "build on it" checklist, and where each one stands

Done means built and tested in DocThread. Exercise means the guide explains how to add it.

| Branch | Item | Status |
|---|---|---|
| 01 | Logging node between start and router | Done: every graph step is logged and timed in `Answer.trace` |
| 01 | Compare `TOP_K` and `CHUNK_SIZE` | Done: `DOCTHREAD_TOP_K`, `DOCTHREAD_CHUNK_SIZE`, `scripts/compare_chunking.py`, `make eval` |
| 02 | `.xlsx` loader | Done |
| 02 | Semantic chunking | Done (`DOCTHREAD_CHUNK_STRATEGY=semantic`) |
| 02 | Delete a file's old chunks before re-ingesting | Done |
| 03 | pgvector as a third database | Done |
| 03 | Page-range and file-type filters | Done (`/v1/search` filters) |
| 04 | Different weights for BM25 and vectors in RRF | Done (`DOCTHREAD_VECTOR_WEIGHT`, `DOCTHREAD_BM25_WEIGHT`) |
| 04 | Compare rerankers on quality, speed and cost | Exercise in [04](04-advanced-retrieval.md); `DOCTHREAD_RERANKER` + `make eval` |
| 05 | Write a `v3` answer prompt and compare with `v2` | Exercise in [05](05-generation.md) |
| 05 | Confidence field in the answer | Done |
| 06 | `DELETE /documents/{source}` | Done |
| 06 | Rate limiting that returns 429 | Done, with `Retry-After` |
| 06 | Fully async streaming | Exercise (streams from a sync generator in a thread pool today) |
| 07 | Stop button and per-file delete | Done |
| 07 | Small command-line client | Done (`docthread ask`, `docthread search`, SDK) |
| 08 | Save each answer's sources with the message | Done |
| 08 | Long-term user facts | Done (`user_facts` table) |
| 09 | Calculator route | Done |
| 09 | `list_documents()` tool for the agent | Done (ReAct agent and MCP) |
| 10 | Document and database routes in parallel | Exercise in [09](09-agentic-rag.md) |
| 10 | Better image descriptions for charts | Done basic (vision model prompt), tune in [10](10-multimodal.md) |
| 11 | Google sign-in | Done via generic OIDC (Google, Entra ID, Okta, Keycloak examples in [11](11-multi-tenant-auth.md)) |
| 11 | Several groups reading one document | Done |
| 11 | Daily question limit per user | Partly: per-principal rate limit and per-tenant daily budgets; per-user daily cap is an exercise |
| 12 | precision@k | Done (plus nDCG@k) |
| 12 | Your own questions, including unanswerable ones | Done: 38 questions, 8 unanswerable |
| 13 | Test the CLI | Done |
| 13 | Property tests for the context window | Done for chunk coverage; context window property is an exercise |
| 14 | Your own attacks and false-alarm rate | Done: 70 attacks, 42 benign, CI gate |
| 14 | Per-user rate limiting | Done |
| 14b | Dedicated safety model, multi-turn and other-language attacks | Other-language rules done; safety model swap in [14b](14b-guardrails-frameworks.md) |
| 15 | Semantic cache inside the vector database | Exercise (Redis + memory backends today) |
| 15 | Tune the cache threshold on your own pairs | Exercise (`DOCTHREAD_SEMANTIC_CACHE_THRESHOLD`) |
| 16 | Langfuse | Documented option in [16](16-observability-grafana.md) |
| 16 | Reranker top score as a metric | Done (`docthread_retrieval_top_score`) |
| 17 | Re-index into a new collection, then switch | Done (blue-green) |
| 17 | High-priority queue for small files | Exercise in [17](17-ingestion-workers.md) |

## Your "next topics" list

| Item | Status |
|---|---|
| Retries with backoff, timeouts, circuit breakers | Done ([18](18-reliability.md)) |
| Fallback models | Done (`DOCTHREAD_LLM_FALLBACK_MODELS`) |
| Per-user rate limits and graceful degradation | Done |
| Docker and CI/CD | Done ([21](21-deploy-kubernetes-byoc.md), [22](22-cicd.md)) |
| Single sign-on | Done (OIDC) |
| Sensitive data detection before ingestion | Done (PII scan with redact or reject) |
| Search as an MCP server | Done ([20](20-mcp-server.md)) |
| Scheduled re-indexing and stale-document reports | Done ([17](17-ingestion-workers.md)) |

## Practice project: Brightvale Energy support assistant (made-up)

The course's practice project is built in as the demo. `data/sample/docs` holds invented billing, outage, error-code, field-crew and hardship-plan documents; `docthread seed-demo` creates invented SQL tables of customers, outages and bills.

| Step | Try | Guides |
|---|---|---|
| 1 | `docthread ask "When is a late fee charged?"` | 01-03 |
| 2 | `docthread ask "What does error E-317 mean?"`: error codes with citations | 04, 05 |
| 3 | Chat in the web app; ask a follow-up like "and is it capped?" | 06-08 |
| 4 | `docthread ask "How many outages per region?"`: the SQL route | 09, 10 |
| 5 | Give the field crew their own group: members outside `field-crew` cannot see `field-crew-safety.md` | 11 |
| 6 | `make eval redteam`, then open Grafana | 12-17 |

## Course mapping

Structure follows the DocuMind RAG course in [krishnaik06/AIsystemdesign](https://github.com/krishnaik06/AIsystemdesign). DocThread's code is an independent implementation; no course code was copied.
