# 03 - Vector databases: memory, Chroma, Qdrant and pgvector

DocThread stores chunk embeddings behind one small interface, `VectorStore`, with four backends you switch with a
single setting. Every backend applies the tenant and group filter inside the database query.

## Where this sits

```mermaid
flowchart LR
    ING[Ingestor<br/>only writer] -->|upsert / delete| VS[(c.store)]
    RET[HybridRetriever] -->|search vector, k, SearchFilter| VS
    VS --- M[MemoryVectorStore<br/>exact cosine, JSON file]
    VS --- C[ChromaVectorStore<br/>HNSW, where filter]
    VS --- Q[QdrantVectorStore<br/>HNSW, payload filter]
    VS --- P[PgVectorStore<br/>HNSW index, SQL WHERE]
```

## Why

- **Nearest-neighbour search** finds chunks whose vectors point the same way as the question's vector. With a
  few thousand chunks you can compare against all of them (exact search). With millions you need an index.
- **ANN (approximate nearest neighbour)**: an index such as **HNSW** (Hierarchical Navigable Small World) builds
  a layered graph where each vector links to its close neighbours. A search starts at the sparse top layer,
  jumps greedily towards the query, and drops down layer by layer. It visits a few hundred nodes instead of
  millions and returns about 95-99% of the true top results. Knobs: `M` (links per node: more memory, better
  recall), `ef_construction` (build effort), `ef` / `hnsw.ef_search` (query effort: higher is slower but more
  accurate).
- **Filters vs collections.** You can isolate tenants in two ways:
  - *One collection, filter on `tenant_id`* (DocThread's default). Simple to operate, one index to tune. The filter
    must be applied inside the search ("pre-filter"); filtering after the top-k would return too few results
    and is a data-leak risk if anyone forgets. Qdrant and pgvector index the payload/column so this is cheap.
  - *One collection per tenant*. Strongest isolation and easy deletion of a whole tenant, but thousands of
    small collections are expensive for most engines. Use it for a handful of large, regulated tenants.

## How it works in DocThread

1. **Contract** - `docthread.vectorstores.base.VectorStore`: `upsert`, `delete(tenant_id, source=None,
   chunk_ids=None)`, `search(vector, k, flt)`, `get(ids, tenant_id)`, `iter_chunks(tenant_id=None)`,
   `list_sources`, `health`. `docthread.core.models.SearchFilter` holds `tenant_id`, `groups` (any-of, or `["*"]`
   for admins), `sources`, `file_types`, `page_min`, `page_max`.
2. **Wiring** - `docthread.container.build_vector_store(settings)` picks the class from `DOCTHREAD_VECTOR_STORE`.
   Libraries are imported lazily inside each class, so you only install what you use.
3. **`MemoryVectorStore`** (`vectorstores/memory.py`) - exact cosine over a dict, persisted to
   `<data_dir>/vectors.json`. Uses `SearchFilter.matches`. Good for demos, tests and up to ~100k chunks.
4. **`ChromaVectorStore`** (`vectorstores/chroma.py`) - `chromadb.HttpClient` when `DOCTHREAD_VECTOR_URL` is set,
   else `PersistentClient(<data_dir>/chroma)`. Collection created with `hnsw:space=cosine`. Chroma metadata
   values must be scalars, so `to_metadata` stores groups as boolean flags `g::<group>` plus `groups_json`, and
   `build_where` translates the filter into `{"$and": [{"tenant_id": {"$eq": ...}}, {"$or": [...groups]}, ...]}`.
   Score = `1 - cosine distance`.
5. **`QdrantVectorStore`** (`vectorstores/qdrant.py`) - `QdrantClient(url=DOCTHREAD_VECTOR_URL)`, embedded on disk
   without a URL, in memory in tests. Creates the collection with cosine distance and keyword payload indexes on
   `tenant_id`, `source`, `groups` (and integer on `page`). `build_filter` makes a `Filter(must=[...])` with
   `MatchValue(tenant_id)`, `MatchAny(groups)`, `MatchAny(source / file_type)` and `Range(page)`. Point ids are
   `uuid5(chunk_id)` because Qdrant only accepts UUIDs or integers. `switch_alias` supports blue-green.
6. **`PgVectorStore`** (`vectorstores/pgvector.py`) - one table `docthread_chunks_<collection>` with `groups TEXT[]`,
   `metadata JSONB`, `embedding vector(<dim>)`, an HNSW index (`vector_cosine_ops`), a btree on
   `(tenant_id, source)` and a GIN index on `groups`. `build_where` produces
   `tenant_id = %s AND groups && %s::text[] AND ...`; the search orders by `embedding <=> query`.
7. **Defence in depth** - every backend re-checks `flt.matches(chunk)` on what the database returned, so a bug
   in a filter translation cannot leak another tenant's chunk.

### Which one should I choose?

| Store | Choose it when | Watch out for |
|---|---|---|
| memory | laptop, tests, demos, < 100k chunks | single process; whole index in RAM |
| Chroma | you want a quick server with a Python-first API | metadata must be scalar; fewer ops features |
| Qdrant | production, many tenants, rich filters, millions of vectors | one more service to run and back up |
| pgvector | you already run Postgres and want one database, SQL joins, transactions | tune `hnsw.ef_search`; vacuum |

### Switch by config

```bash
# Qdrant (docker run -p 6333:6333 qdrant/qdrant)
pip install 'docthread[qdrant]'
export DOCTHREAD_VECTOR_STORE=qdrant DOCTHREAD_VECTOR_URL=http://localhost:6333 DOCTHREAD_COLLECTION=docthread

# Chroma (docker run -p 8001:8000 chromadb/chroma)
pip install 'docthread[chroma]'
export DOCTHREAD_VECTOR_STORE=chroma DOCTHREAD_VECTOR_URL=http://localhost:8001

# pgvector (docker run -e POSTGRES_PASSWORD=dev -p 5432:5432 pgvector/pgvector:pg16)
pip install 'docthread[pgvector]'
export DOCTHREAD_VECTOR_STORE=pgvector DOCTHREAD_VECTOR_URL=postgresql://postgres:dev@localhost:5432/postgres
```
Then re-ingest (`docthread ingest data/sample/docs`) or run a blue-green re-index (doc 17). Vectors are not copied
between stores automatically.

## Configuration

| Setting | Default | Meaning |
|---|---|---|
| `DOCTHREAD_VECTOR_STORE` | `memory` | `memory`, `chroma`, `qdrant`, `pgvector` |
| `DOCTHREAD_VECTOR_URL` | none | server URL; embedded/local mode when empty (pgvector falls back to `DOCTHREAD_DATABASE_URL`) |
| `DOCTHREAD_COLLECTION` | `docthread` | collection (Chroma/Qdrant) or table suffix (pgvector) |
| `DOCTHREAD_EMBEDDING_DIM` | `384` | vector size; must match the embedder and the existing collection |

## Try it

```bash
python3 -m pytest tests/unit/vectorstores -q
```
Expected: `34 passed, 3 skipped` (the skipped ones need `chromadb`, `qdrant-client` or `psycopg`
installed). After `pip install qdrant-client` the Qdrant round-trip test runs too, using an in-memory Qdrant.

## Tests

- `tests/unit/vectorstores/test_vs_contract.py` - the shared contract suite (tenant scope, ordering, groups,
  sources, file types, page range, get, iter, delete, upsert, health), parametrized over `MemoryVectorStore`,
  Chroma with a fake client and Qdrant with a fake client. The fakes in `vs_fakes.py` evaluate the filters
  themselves, so a store that forgets to push a filter down fails. Add a new backend to `STORES` to test it.
- `tests/unit/vectorstores/test_vs_backends.py` - Chroma `where` shapes, scalar metadata, Qdrant filter and
  payload indexes, alias switch, pgvector SQL (with a fake connection) and real-library smoke tests.

## Production notes

- **Dimension changes** (new embedding model) need a new collection: build it with the blue-green re-index.
- **Recall vs latency**: raise Qdrant `hnsw_config.ef` or `SET hnsw.ef_search = 100` in Postgres if good
  chunks are missed; measure with the evaluation suite (doc 12).
- **Backups**: Qdrant snapshots, `pg_dump`, or a copy of the Chroma directory. The originals store lets you
  rebuild any index from scratch, which is often the simplest disaster-recovery plan.
- **Filtered HNSW**: very selective filters (a tiny tenant in a huge collection) can hurt recall in some
  engines. Qdrant handles this with payload indexes; for pgvector consider partial indexes or partitioning by
  tenant when a tenant is very large.

## Build on it

- [ ] Add `MilvusVectorStore` and make it pass the contract suite (write a fake client like `vs_fakes.py`).
- [ ] Add a `tenant_per_collection` mode to `QdrantVectorStore` for regulated tenants.
- [ ] Expose `ef` / `ef_search` as settings and plot recall against latency for the sample data.

## Course mapping

Covers the **vector databases** branch of the DocuMind course (krishnaik06/AIsystemdesign): embeddings storage,
ANN indexes, metadata filtering and choosing a vector database, extended with tenant-safe filter push-down and a
contract test suite.
