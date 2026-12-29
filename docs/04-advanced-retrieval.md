# 04 - Advanced retrieval: hybrid search, query transforms, reranking and Corrective RAG

DocThread finds the right chunks by running vector search and BM25 keyword search side by side, fusing them with
weighted Reciprocal Rank Fusion, reranking the result against the question, and grading it before generation.

## Where this sits

```mermaid
flowchart LR
    Q[question] --> T[transform<br/>rewrite / multi-query / HyDE / decompose]
    T --> V[vector search<br/>c.store.search]
    T --> B[BM25 search<br/>c.bm25.search]
    V --> F[weighted RRF<br/>rrf_merge]
    B --> F
    F --> R[rerank<br/>lexical / llm / cross-encoder]
    R --> E[parent expansion<br/>optional]
    E --> G[Corrective RAG grader]
    G -->|relevant| GEN[generation, doc 05]
    G -->|none relevant| RW[rewrite + retry] --> G2{still none?}
    G2 -->|web on| WEB[web search]
    G2 -->|web off| IDK["I don't know"]
```

## Why

- **Vector search** understands meaning ("money owed after the due date" finds "late fee") but misses exact codes
  like `E-317`. **BM25** is the opposite: great at exact words, blind to synonyms. Running both and fusing them
  gives you the best of each.
- **Reciprocal Rank Fusion** combines lists by rank, not by raw score. A cosine score (0..1) and a BM25 score
  (0..30) are not comparable, but "rank 1 in both lists" always is.
- **Query transforms** fix bad questions: follow-ups that say "it", vague questions, or two questions in one.
- **Reranking** looks at the question and each candidate together, which is more precise than the first search.
- **Corrective RAG (CRAG)** checks that what we retrieved is actually relevant. If it is not, we try once more and
  then say "I don't know" instead of letting the model guess. This is the single biggest guard against
  hallucinated answers.

## How it works in DocThread

1. **Entry point** - `docthread.retrieval.hybrid.HybridRetriever(c)`, available as `c.retriever`.
   Call `retrieve(query, flt, k=None, transform=None, history=None, reranker=None, expand=None)`.
   It returns `RetrievalResult(chunks, queries, trace, usage)`.
2. **Filter first** - `flt` is a `SearchFilter` built by `c.search_filter(principal)`. It carries the tenant id and
   the groups the caller may see. Both `c.store.search` and `c.bm25.search` apply it *inside* the search, and
   `HybridRetriever.search_one` checks `flt.matches(chunk)` again on every hit (defence in depth). A chunk from
   another tenant or a hidden group (for example `field-crew-safety.md` for a user without `field-crew`) can
   never come back.
3. **Transform** - `docthread.retrieval.transforms.QueryTransformer.plan()` returns a `QueryPlan`:
   - `none`: the question as typed.
   - `rewrite`: prompt `rewrite@v1` (task `rewrite`) makes the question standalone using the history.
   - `multi-query`: prompt `multi_query@v1`; the original plus up to 3 paraphrases; results are **unioned**
     (`union()` keeps each chunk once with its best score).
   - `hyde`: prompt `hyde@v1` writes a hypothetical answer passage; we **embed the passage** while BM25 still
     uses the real question.
   - `decompose`: prompt `decompose@v1` splits "A and B" into sub-questions; results are **interleaved**
     (`interleave()` takes rank 1 of each sub-question, then rank 2, ...) so every part gets a seat.
   If the LLM fails or returns bad JSON, `docthread.retrieval.llmcall.call_json` returns `None` and the plan falls
   back to the original query. A flaky model never breaks search.
4. **Search one query** - `search_one()` embeds the query (`c.embedder.embed`), takes `candidate_k` hits from the
   vector store and `candidate_k` from BM25, and fuses them with `rrf_merge()`:

   ```
   score(chunk) = vector_weight / (rrf_k + rank_in_vector_list) + bm25_weight / (rrf_k + rank_in_bm25_list)
   ```

   With `rrf_k = 60`, a chunk ranked 1st by both lists scores `1/61 + 1/61 = 0.0328`. A chunk only BM25 found at
   rank 1 scores `1/61 = 0.0164`. The `retriever` field tells you who found it: `vector`, `bm25` or `bm25+vector`.
5. **Rerank** - `docthread.retrieval.rerank.build_reranker(c, name)`:
   - `none`: keep the fusion order.
   - `lexical` (default, offline): `0.55 x term overlap + 0.35 x BM25-over-candidates / max + 0.10 x fused score / max`.
     Scores land in 0..1, so `min_relevance` and dashboards make sense.
   - `llm`: prompt `rerank@v1` (task `rerank`) scores every passage; if the list length is wrong it falls back to
     lexical.
   - `cross-encoder`: `sentence_transformers.CrossEncoder` (lazy import, `pip install 'docthread[local-models]'`),
     logits squashed with a sigmoid.
   The top `k` (default `top_k`) are kept. The top score goes to the Prometheus histogram
   `docthread_retrieval_top_score`, and every stage time to `docthread_stage_duration_seconds{stage=...}`
   (`transform`, `vector`, `bm25`, `rerank`, `expand`, `retrieve`).
6. **Parent-document expansion (optional)** - `expand_neighbours()` glues the previous and next chunk of the same
   source (by `metadata.chunk_index`) onto each hit, reading `c.store.iter_chunks(tenant_id)` and applying the
   same filter, so a neighbour in a hidden group is never added. The chunk id stays the same, so citations work.
7. **Corrective RAG** - `docthread.retrieval.grading.CorrectiveRAG(c).run(question, flt, ...)` returns a
   `CRAGResult(chunks, queries, trace, usage, action)`:
   - `ChunkGrader.grade()` asks prompt `grade@v1` (task `grade`) about each chunk and drops irrelevant ones
     (`action="use"`). If the LLM is down it falls back to term overlap >= 0.2.
   - None relevant: rewrite once (`rewrite@v1`) and retry with `multi-query` (`action="rewrite"` if that works).
   - Still none: `docthread.agents.web.web_chunks()` if web search is allowed (`action="web"`), otherwise no chunks
     (`action="idk"`), and the generator answers "I don't know based on the documents I can see."

## Configuration

| Setting | Default | What it does |
|---|---|---|
| `DOCTHREAD_TOP_K` | `5` | Chunks kept after reranking (per request: `options.top_k`, 1-50) |
| `DOCTHREAD_CANDIDATE_K` | `20` | Hits taken from each of vector and BM25 before fusion |
| `DOCTHREAD_RRF_K` | `60` | RRF damping constant; higher = ranks matter less |
| `DOCTHREAD_VECTOR_WEIGHT` | `1.0` | Weight of the vector list in RRF |
| `DOCTHREAD_BM25_WEIGHT` | `1.0` | Weight of the BM25 list in RRF (0 = vector only) |
| `DOCTHREAD_RERANKER` | `lexical` | `none`, `lexical`, `llm`, `cross-encoder` |
| `DOCTHREAD_QUERY_TRANSFORM` | `rewrite` | `none`, `rewrite`, `multi-query`, `hyde`, `decompose` (per request: `transform`) |
| `DOCTHREAD_WEB_SEARCH_ENABLED` | `false` | Lets CRAG fall back to web search |
| `DOCTHREAD_PARENT_EXPANSION` | `false` | *Proposed setting* - read with `getattr`, add to `config.py` to use from env |
| `DOCTHREAD_CROSS_ENCODER_MODEL` | `cross-encoder/ms-marco-MiniLM-L-6-v2` | *Proposed setting* for the cross-encoder reranker |
| `DOCTHREAD_CRAG_ENABLED` | `true` | *Proposed setting* - turn the grader off to save LLM calls |

Settings marked *proposed* are read with `getattr(c.settings, name, default)`, so the code already works with the
default. Until they are added to `src/docthread/config.py`, the environment variable is ignored.

## Try it

```bash
cd /home/user/docthread
export PYTHONPATH=src DOCTHREAD_DATA_DIR=/tmp/docthread-demo
python -m docthread seed-demo                       # sample docs + demo SQL db, tenant "default"
python -m docthread search "late fee" --top-k 2
```

Expected (trimmed): the billing policy first, found by both retrievers.

```json
{"results": [{"source": "billing-policy.md", "score": 1.0, "retriever": "bm25+vector", ...},
             {"source": "hardship-plan.md", "score": 0.49, "retriever": "bm25+vector", ...}],
 "queries": ["late fee"]}
```

Compare transforms from Python:

```python
from docthread.container import get_container
from docthread.core.models import Principal
c = get_container()
p = Principal(user_id="me", tenant_id="default", groups=["public"])
for t in ["none", "multi-query", "hyde", "decompose"]:
    r = c.retriever.retrieve("What is the late fee cap and how often are hardship customers reviewed?",
                             c.search_filter(p), transform=t)
    print(t, r.queries, [x.chunk.source for x in r.chunks])
```

`decompose` prints two sub-questions and both `billing-policy.md` and `hardship-plan.md` near the top.

## Tests

`python3 -m pytest tests/unit/retrieval -q` covers:

- `test_rrf_scores_are_weighted_reciprocal_ranks`, `test_rrf_weights_change_the_order`,
  `test_bm25_weight_zero_matches_vector_order` - the RRF maths and weights.
- `test_transforms`, `test_hyde_embeds_the_passage`, `test_decompose_covers_each_sub_question`,
  `test_transform_falls_back_when_llm_fails` - each transform.
- `test_none_reranker_keeps_order`, `test_lexical_reranker_prefers_overlap`, `test_llm_reranker_uses_scores_and_falls_back`,
  `test_cross_encoder_reranker_with_stub` - each reranker (the cross-encoder with a stub module, no download).
- `test_tenant_isolation`, `test_group_isolation`, `test_search_filter_rechecked`,
  `test_expansion_never_crosses_groups` - isolation.
- `tests/unit/retrieval/test_corrective_rag.py` - grading, retry, web fallback and "I don't know".

## Production notes

- **Cost**: CRAG grades each of the top-k chunks with one LLM call. With `top_k=5` that is 5 small calls per
  question. Use a small, cheap model for `grade`, or set `DOCTHREAD_CRAG_ENABLED=false` once your evaluation scores
  show retrieval is good enough.
- **Latency**: `multi-query` and `decompose` multiply the searches (up to 4). The LLM reranker adds one call.
  Watch `docthread_stage_duration_seconds{stage="rerank"}` in Grafana.
- **BM25 lives in memory** and is rebuilt from the vector store at start-up (`c.bm25` in `container.py`). For
  millions of chunks, move keyword search into the vector database (Qdrant sparse vectors, pgvector + `tsvector`).
- **Parent expansion** scans the tenant's chunks; fine for the memory store, slow for large remote stores. Keep it
  off unless your chunks are small.
- **Security**: the filter is applied inside every search and checked again. Only the ingestion path writes
  indexes; retrieval is read-only.
- **Failure mode**: if the LLM provider is down, transforms, the LLM reranker and the grader all fall back to
  offline behaviour, so search keeps working.

## Build on it

- [ ] Add a `step-back` transform (ask a more general question first) as a new prompt `step_back@v1` and a handler
      in `QueryTransformer`.
- [ ] Tune `DOCTHREAD_VECTOR_WEIGHT` / `DOCTHREAD_BM25_WEIGHT` with `docthread eval` and plot recall@5 for each setting.
- [ ] Add a Maximal Marginal Relevance (MMR) step after reranking so the top 5 are not five near-duplicates.
- [ ] Cache embeddings of frequent queries to cut the vector-search latency.

## Course mapping

Covers branch **04 - advanced retrieval** (hybrid search, RRF, query rewriting, multi-query, HyDE, reranking)
and the Corrective RAG part of branch **09 - agentic RAG** of the DocuMind course by krishnaik06
(krishnaik06/AIsystemdesign). The code here is DocThread's own implementation.
