# DocThread documentation: the learning path

Read in order the first time. Each guide follows the same shape: **where this sits** (a diagram), **why**, **how it works in DocThread** (real files and functions), **configuration** (`DOCTHREAD_*` settings), **try it** (commands with the output to expect), **tests**, **production notes**, **build on it** (exercises) and **course mapping**.

New to the project? Look at the [end-to-end architecture](images/00-end-to-end-architecture.png) and the [codebase map](images/01-codebase-map.png) first, then read [00](00-overview.md) and [01](01-basic-rag.md).

| # | Guide | You learn | Course branch |
|---|---|---|---|
| 00 | [Overview and feature map](00-overview.md) | What DocThread is, how the course maps to it, what is done | all |
| 01 | [Basic RAG and quick start](01-basic-rag.md) | Load, chunk, embed, store, retrieve, generate; mock mode; the container | 01-basic-rag |
| 02 | [Ingestion](02-ingestion.md) | Loader registry, chunking strategies, metadata, PII scan, delete-before-reindex | 02-ingestion |
| 03 | [Vector databases](03-vector-databases.md) | ANN and HNSW, memory / Chroma / Qdrant / pgvector, filters vs collections | 03-vector-databases |
| 04 | [Advanced retrieval](04-advanced-retrieval.md) | Hybrid search, weighted RRF, rewrite / multi-query / HyDE / decompose, rerankers, CRAG | 04-advanced-retrieval |
| 05 | [Generation](05-generation.md) | Versioned YAML prompts, structured output, checked citations, "I don't know", streaming | 05-generation |
| 06 | [REST API](06-api.md) | FastAPI app, middleware, errors, SSE, every endpoint with curl | 06-api |
| 07 | [Web app](07-web-ui.md) | The React console: chat, knowledge base, admin, insights, evaluation | 07-chat-ui |
| 08 | [Memory](08-memory.md) | Server-side sessions, summaries within a budget, follow-ups, user facts | 08-memory |
| 09 | [Agentic RAG](09-agentic-rag.md) | LangGraph pipeline, routing, text-to-SQL, web, calculator, ReAct | 09-agentic-rag |
| 10 | [Multimodal](10-multimodal.md) | PDF tables, images, spreadsheets as SQL, GraphRAG concepts | 10-multimodal-rag |
| 11 | [Multi-tenant auth](11-multi-tenant-auth.md) | Tenants, users, groups, API keys, JWT, OIDC SSO, RBAC + ABAC | 11-multi-tenant |
| 12 | [Evaluation](12-evaluation.md) | Golden set, hit rate, recall@k, precision@k, MRR, nDCG, faithfulness, judge, CI gate | 12-evaluation |
| 13 | [Testing](13-testing.md) | Test pyramid, fakes, unit / integration / live / property / contract tests | 13-testing |
| 14 | [Guardrails and AI security](14-guardrails-ai-security.md) | OWASP LLM Top 10, input / retrieved / output guards, grounding, red-team gate | 14-guardrails |
| 14b | [Guardrail frameworks](14b-guardrails-frameworks.md) | NeMo Guardrails, Llama Guard and when to swap | 14b-nemo-guardrails |
| 15 | [Performance and cost](15-performance.md) | Exact + semantic cache, rate limits, budgets, model routing | 15-performance |
| 16 | [Observability and Grafana](16-observability-grafana.md) | Logs, traces, metrics, the four AI dashboards, alerts, feedback | 16-observability |
| 17 | [Ingestion workers](17-ingestion-workers.md) | Jobs, retries, scheduler, stale report, blue-green re-index | 17-ingestion-workers |
| 18 | [Reliability](18-reliability.md) | Retries with jitter, circuit breakers, fallback models, graceful degradation | 18 (planned in course) |
| 19 | [Python SDK](19-python-sdk.md) | `docthread-sdk`: sync and async clients, streaming, errors, LangChain adapter | extension |
| 20 | [MCP server](20-mcp-server.md) | Exposing search and ask to Claude Desktop and IDEs | extension |
| 21 | [Deploy to your cluster](21-deploy-kubernetes-byoc.md) | Docker, Compose, Helm on EKS / AKS / GKE / on-prem, TLS, OIDC, upgrades | extension |
| 22 | [CI/CD](22-cicd.md) | Every GitHub Actions pipeline, secrets, environments, branch protection | extension |
| 23 | [AI SDLC and AI security](23-ai-sdlc-and-ai-security.md) | Lifecycle, threat model, OWASP / NIST AI RMF / ISO 42001 mapping, supply chain | extension |
| 24 | [Usage guide](24-usage-guide.md) | How each kind of user works with DocThread, end to end | - |
| 25 | [Demo](25-demo.md) | The clickable demo build and a recorded terminal session | - |

Reference: [CLI](reference/cli.md) · [REST contract](dev/API_CONTRACT.md) · [Module contracts](dev/CONTRACTS.md) · [Architecture](../ARCHITECTURE.md)
