# Changelog

## 1.0.0 - 2026-12-28

First release.

- Ingestion: loader registry (md, txt, pdf, html, docx, csv, xlsx, json), fixed / recursive / markdown / semantic chunking, contextual headers, PII and secret scan with redact or reject, incremental and delete-before-reindex, originals kept for re-indexing.
- Vector stores: in-memory, Chroma, Qdrant, pgvector behind one contract with filters pushed down.
- Retrieval: vector + BM25 hybrid with weighted RRF, rewrite / multi-query / HyDE / decompose, lexical / LLM / cross-encoder rerankers, neighbour expansion, corrective RAG grading.
- Generation: versioned YAML prompts, structured cited answers, citation validation, "I don't know", token streaming.
- Agentic pipeline on LangGraph: documents, read-only text-to-SQL, web search, calculator, chat and a ReAct tool agent.
- Memory: server-side sessions (SQLite, Redis, Postgres), summaries within a token budget, follow-up rewriting, user facts.
- Multimodal: PDF tables, image descriptions with a vision model, spreadsheets as SQL tables.
- Security: tenants, users, groups, hashed API keys, JWT, OIDC SSO with just-in-time users, RBAC + ABAC, audit log; guardrails for injection, jailbreaks, PII, grounding; 112-prompt red-team set with a CI gate; NeMo Guardrails adapter.
- Performance: exact and semantic answer cache, per-principal rate limits, per-tenant daily token and cost budgets, model router, degraded answers.
- Reliability: retries with full jitter, circuit breakers, model fallback chain.
- Interfaces: REST API (FastAPI, OpenAPI), SSE streaming, Python SDK (sync, async, LangChain adapter), MCP server (stdio and HTTP), `docthread` CLI, React web console.
- Evaluation: 38-question golden set, hit rate, recall@k, precision@k, MRR, nDCG, faithfulness, refusal accuracy, LLM judge, RAGAS adapter, CI gate.
- Operations: Prometheus metrics, four Grafana AI dashboards, SLO alerts, OpenTelemetry, JSON logs, feedback.
- Delivery: Dockerfiles, Compose full stack, Helm chart for any Kubernetes, Kustomize overlays, GitHub Actions for CI, security scanning, signed images with SBOM, Helm releases and deploys.

Known limits: real providers and backends were tested with fakes and mocks only; images and the Helm install were validated by lint and schema checks, not on a live cluster.
