# Internal contracts (read before changing a module)

Everything hangs off `docthread.container.DocThread` (call it `c`). Components are lazy `cached_property`s.
Tests build `DocThread(Settings(env="test", mode="mock", ...))` and may inject fakes: `DocThread(settings, llm=FakeLLM())`.

## Already built (spine)
- `docthread.config.Settings` - all settings (`DOCTHREAD_*`).
- `docthread.core.models` - `Principal`, `Document`, `Chunk`, `ScoredChunk`, `SearchFilter`, `Citation`, `Usage`, `Answer`, `new_id`, `sha256`, `Timer`.
- `docthread.core.errors` - `DocThreadError` hierarchy (status_code, code).
- `docthread.core.db.Database` - `execute/query/one/executescript/transaction/ping` with `?` placeholders. Each module creates its own tables with `CREATE TABLE IF NOT EXISTS` in its constructor.
- `docthread.core.contracts` - `GuardResult`, `GuardrailsPort`, `CachePort`, `BudgetPort` + Null implementations.
- `docthread.core.text` - `terms`, `count_tokens`, `sentences`, `overlap_ratio`.
- `docthread.providers.llm` - `FakeLLM`, `OpenAICompatLLM`, `AnthropicLLM`, `ResilientLLM`, `LLMResult`, `parse_json`. Call `c.llm.complete(messages, task=..., meta=..., json_mode=...)`. FakeLLM tasks: chat, route, rewrite, multi_query, hyde, decompose, grade, rerank, answer, answer_stream, summarize, sql, judge, describe_image, web_answer.
- `docthread.providers.embeddings` - `HashEmbedder`, `cosine`. `c.embedder.embed(list[str])`.
- `docthread.vectorstores.memory.MemoryVectorStore` implementing `docthread.vectorstores.base.VectorStore`.
- `docthread.retrieval.bm25.BM25Index` - `add(chunks)`, `remove(tenant_id=, source=)`, `search(query, k, flt)`.
- `docthread.prompts.registry.PromptRegistry` - `c.prompts.get("answer@v2").render(**vals)`.
- `docthread.generation.answerer.Answerer` - `generate(GenerationInput) -> Answer`, `stream(GenerationInput) -> Iterator[StreamEvent]`.

## To build (owner in brackets)
- [ingestion] `docthread.ingestion.pipeline.Ingestor(c)`:
  `ingest_bytes(data: bytes, filename: str, principal, groups=None, metadata=None) -> IngestResult`,
  `ingest_path(path, principal, groups=None) -> list[IngestResult]`, `delete_source(source, principal) -> int`,
  `reindex(principal, sources=None) -> list[IngestResult]`, `stale_sources(principal) -> list[dict]`.
  Must: PII scan before anything is stored; delete old chunks of the source (store AND `c.bm25`) before upsert;
  skip unchanged content (same sha256); stamp metadata `tenant_id, groups, file_type, page, section, content_hash, ingested_at, chunk_index`.
  Chunk ids: `c_` + 12 hex of sha256(tenant|source|index|text). Invalidate `c.cache` for the tenant after writes.
- [ingestion] `docthread.workers.queue.JobQueue(c)`: `submit(kind, payload, principal) -> job dict`, `get(job_id, principal)`, `list(principal)`; backends inline/thread/rq.
- [retrieval] `docthread.retrieval.hybrid.HybridRetriever(c)`: `retrieve(query, flt, k=None, transform=None, history=None) -> RetrievalResult(chunks, queries, trace)`.
- [agents] `docthread.memory.store.build_session_store(c)`, `docthread.memory.conversation.ConversationMemory(c)`.
- [agents] `docthread.agents.graph.AskPipeline(c)`: `ask(question, principal, session_id=None, options=None) -> Answer`,
  `stream(...) -> Iterator[dict]` yielding `{"event": name, "data": {...}}` per API_CONTRACT.md. Order: budget check -> input guard -> cache -> memory/rewrite -> route -> (documents: transform, hybrid, rerank, grade/CRAG, screen, generate) | sql | web | calculator | chat -> output check -> cache put -> memory append -> budget record -> metrics.
- [agents] `docthread.agents.sql.SQLTool(c)`, `docthread.agents.web.build_web_search(settings)`.
- [platform] `docthread.guardrails.engine.Guardrails(c)` (GuardrailsPort), `docthread.performance.cache.AnswerCache(c)` (CachePort),
  `docthread.performance.budget.BudgetManager(c)` (BudgetPort), `docthread.performance.ratelimit.RateLimiter(c).hit(key)` raises RateLimited,
  `docthread.auth.service.AuthService(c)`, `docthread.auth.rbac.has_permission(role, perm)`, `docthread.observability.*`, `docthread.api.app.create_app(container=None)`, `docthread.mcp_server.server`, `docthread.cli:main`.
- [eval] `docthread.evaluation.*` uses only `c.retriever`, `c.pipeline.ask`.

Rules for all code: Python 3.11+, type hints, ruff clean (line length 110), no network in tests (mock mode),
no secrets in code, tenant filter applied inside every search, only the ingestion path writes indexes.
