# 01 - Basic RAG and quick start: the smallest complete loop

Retrieval-augmented generation in one line: **find the passages that answer the question, give only those to the model, and make it cite them.** This guide runs DocThread in mock mode and walks the core loop through the real code.

## Where this sits

```mermaid
flowchart LR
  subgraph Ingest once
    F[file] --> L[load] --> C[chunk] --> E[embed] --> S[(store + BM25)]
  end
  subgraph Every question
    Q[question] --> QE[embed question] --> R[retrieve top k] --> P[prompt with numbered blocks] --> M[model] --> A[answer with citations]
  end
  S --> R
```

## Why

A model on its own answers from training data: it cannot know your billing policy, and it will guess confidently. RAG fixes both problems. The retrieval step brings in your current text, and the citation rule makes every claim checkable. Everything else in DocThread (hybrid search, guardrails, tenants, caching) makes this loop more accurate, safer, cheaper or easier to run.

## How it works in DocThread

### Step 1. Settings and mock mode

`src/docthread/config.py` holds every setting as a typed field, read from `DOCTHREAD_*` environment variables or a `.env` file. The default is `DOCTHREAD_MODE=mock`, and in that mode `build_llm` and `build_embedder` return fakes:

- `FakeLLM` (`src/docthread/providers/llm.py`) answers by picking the context sentences that share the most words with the question and citing their chunk ids. It also handles routing, rewriting, grading and SQL with simple rules, so the whole pipeline runs offline.
- `HashEmbedder` (`src/docthread/providers/embeddings.py`) turns text into a 384-number vector by hashing words and letter trigrams. Similar wording gives similar vectors, which is enough for tests and demos.

Set `DOCTHREAD_MODE=live` and a provider to use real models. Nothing else in the code changes.

### Step 2. The container

`src/docthread/container.py` builds each component once, the first time it is used: `c.llm`, `c.embedder`, `c.store`, `c.bm25`, `c.prompts`, `c.ingestor`, `c.retriever`, `c.answerer`, `c.pipeline`, `c.auth`, `c.guards`, `c.cache` and more. The API, the MCP server, the workers and the CLI all share it. Tests build their own container and swap in fakes:

```python
from docthread.config import Settings
from docthread.container import DocThread
from docthread.providers.llm import FakeLLM

c = DocThread(Settings(env="test", mode="mock"), llm=FakeLLM())
```

### Step 3. Ingest: load, chunk, embed, store

`c.ingestor.ingest_bytes(data, "billing-policy.md", principal)` (in `src/docthread/ingestion/pipeline.py`):

1. picks a loader by file extension (`loaders.py`) and gets plain text plus metadata such as the page number;
2. scans for personal data (`pii.py`) and redacts it, before anything is stored;
3. splits the text into chunks of about `DOCTHREAD_CHUNK_SIZE` tokens (`chunking.py`; the default `markdown` strategy splits on headings and records the heading path as `section`);
4. embeds each chunk with `c.embedder` and stamps `tenant_id`, `groups`, `source`, `section` and `content_hash`;
5. deletes any older chunks of the same source, then writes the new ones to the vector store and the BM25 keyword index.

### Step 4. Retrieve

`c.retriever.retrieve(question, flt)` (`src/docthread/retrieval/hybrid.py`) embeds the question, runs a vector search and a BM25 keyword search, merges both rankings with Reciprocal Rank Fusion, reranks, and keeps the best `DOCTHREAD_TOP_K`. The `SearchFilter` carries the caller's tenant and groups and is applied inside each search, so another tenant's chunks can never come back.

### Step 5. Generate with citations

`c.answerer.generate(...)` (`src/docthread/generation/answerer.py`) numbers each chunk as a block like `[c_bbf227aea99f] (billing-policy.md · Late payments)`, renders the versioned prompt `answer@v2` from `src/docthread/prompts/templates/answer.yaml`, and asks for JSON with `answer`, `citations` and `confidence`. It then checks every cited id against the blocks it actually sent. Unknown ids are removed, and if nothing valid is left the answer is regenerated once or replaced with "I don't know based on the documents I can see."

### Step 6. The router

`c.pipeline.ask(question, principal)` (`src/docthread/agents/graph.py`) wraps the loop in a LangGraph state graph. Its router sends greetings to plain chat, counting questions to SQL, arithmetic to a calculator and everything else to documents. [09](09-agentic-rag.md) covers the full graph.

## Configuration

| Setting | Default | Meaning |
|---|---|---|
| `DOCTHREAD_MODE` | `mock` | `mock` wires fakes; `live` uses the providers below |
| `DOCTHREAD_LLM_PROVIDER` / `DOCTHREAD_LLM_MODEL` | `fake` / `gpt-4o-mini` | `openai`, `anthropic`, `ollama` |
| `DOCTHREAD_EMBEDDING_PROVIDER` / `DOCTHREAD_EMBEDDING_DIM` | `hash` / `384` | `openai`, `ollama`, `sentence-transformers` |
| `DOCTHREAD_VECTOR_STORE` | `memory` | `chroma`, `qdrant`, `pgvector` |
| `DOCTHREAD_CHUNK_STRATEGY` / `DOCTHREAD_CHUNK_SIZE` / `DOCTHREAD_CHUNK_OVERLAP` | `markdown` / `400` / `60` | Chunking |
| `DOCTHREAD_TOP_K` / `DOCTHREAD_CANDIDATE_K` | `5` / `20` | Final chunks / candidates per retriever |
| `DOCTHREAD_DATA_DIR` / `DOCTHREAD_DATABASE_URL` | `./.docthread` / SQLite file | Where state lives |

## Try it

```bash
pip install -e ".[dev]"
docthread seed-demo
```

Expected (the key differs each run and is shown once):

```text
SQL demo database: data/sample/brightvale.db
Created tenant 'default'. Owner API key (shown once, store it safely):
  sk_live_...
  billing-policy.md: 5 chunks
  error-codes.md: 2 chunks
  field-crew-safety.md: 4 chunks
  hardship-plan.md: 1 chunks
  outage-response.md: 4 chunks
Seeded tenant 'default' with 16 chunks from data/sample/docs
```

```bash
docthread ask "When is a late fee charged?"
```

```text
"answer": "A late fee of 2% of the unpaid balance is charged when a bill is unpaid 30 days after the issue date. [c_bbf227aea99f] The late fee is capped at 25 dollars per bill. [c_bbf227aea99f]",
"citations": [{"source": "billing-policy.md", "label": "billing-policy.md · Brightvale Energy billing policy (made-up sample data) > Late payments", ...}],
"route": "documents", "grounded": true, ...
```

Ask a follow-up in the same session, and a question for the SQL route:

```bash
docthread ask "Is it capped?" --session <session_id from the previous answer>
docthread ask "How many outages per region?" --stream
# Found 5 rows: region=West, outages=17; region=East, outages=16; ...
# Sources:
#   - table outages
```

Ask something the documents do not cover, and DocThread refuses instead of guessing:

```bash
docthread ask "Who won the cricket match yesterday?"
# "answer": "I don't know based on the documents I can see.", "refused": true
```

## Tests

`tests/unit/core/test_spine.py` covers the spine (models, text helpers, BM25, memory store, prompts, answerer, providers, retries, circuit breaker, degraded answers). Run everything with `make test` (731 tests, about 15 seconds, no network).

## Production notes

- Mock answers are extractive and only as good as word overlap. Judge quality with real models and `make eval`.
- Changing the embedding model or dimension requires a full re-index (see [17](17-ingestion-workers.md) for blue-green re-indexing).
- Always set `DOCTHREAD_JWT_SECRET` and keep `DOCTHREAD_AUTH_ENABLED=true` outside a laptop; `docthread doctor` warns when the default secret is in use.

## Build on it

- [ ] Change `DOCTHREAD_TOP_K` to 2 and 10, run `make eval`, and compare hit rate and faithfulness.
- [ ] Add a `print`-free logging step: read `Answer.trace` and chart the time of each step.
- [ ] Point `DOCTHREAD_LLM_PROVIDER=ollama` at a local model and compare answers with mock mode.

## Course mapping

Covers branch `01-basic-rag` of the DocuMind course ([krishnaik06/AIsystemdesign](https://github.com/krishnaik06/AIsystemdesign)): load, chunk, embed and store, retrieve, generate, router, CLI and UI.
