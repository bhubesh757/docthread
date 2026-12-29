# 15 - Performance and cost: answer cache, rate limits, tenant budgets and model routing

DocThread answers repeated questions from a cache in milliseconds, stops one noisy user from slowing down everyone,
stops one tenant from spending the whole LLM bill, and sends easy questions to a cheaper model.

## Where this sits

```mermaid
flowchart LR
    REQ[POST /v1/chat] --> RL[RateLimiter.hit<br/>token bucket per user]
    RL -- empty --> E429[429 + Retry-After]
    RL --> B[BudgetManager.check<br/>tenant tokens + USD today]
    B -- spent --> E429
    B --> G[input guard]
    G --> CG{AnswerCache.get<br/>exact, then semantic}
    CG -- hit --> OUT[answer, cached=true]
    CG -- miss --> MR[choose_model<br/>cheap or strong] --> PIPE[retrieve + generate]
    PIPE --> CP[AnswerCache.put] --> BR[BudgetManager.record] --> OUT
    ING[ingestion writes] -.-> INV[invalidate_tenant]
```

## Why

- **LLM calls are the slow and expensive part** of every answer (often 1-5 s and most of the cost). Many users
  ask the same things ("what is the late fee?"), so a cache can remove a large share of calls.
- **Rate limits** protect latency for everyone: a script hammering the API should get 429s, not take all the
  worker threads. They also blunt brute-force attempts on API keys.
- **Budgets** turn a runaway loop or an abusive tenant into a clear "budget exceeded" message instead of a
  surprise invoice (OWASP LLM10, unbounded consumption).
- **Model routing**: a short factual question does not need the most expensive model. Prices per million
  tokens differ by 10-20x between small and large models (`PRICES` in `src/docthread/providers/llm.py`).

## How it works in DocThread

### 1. Answer cache (`src/docthread/performance/cache.py`, class `AnswerCache`, `CachePort`)

1. `normalise(question)`: lower-case, collapse spaces, strip trailing `?!.`.
2. **Exact key**: `sha256(normalised question | tenant | sorted visible groups | prompt ref)` stored as
   `docthread:cache:<tenant>:x:<hash>`. Owners and admins use the groups value `*` (they see all groups), so an admin's
   answer, which may cite restricted documents, is never served to a member.
3. **Semantic layer**: on an exact miss the question is embedded with `c.embedder` and compared (cosine) with the
   cached questions of the same tenant + groups + prompt scope. A similarity `>= DOCTHREAD_SEMANTIC_CACHE_THRESHOLD`
   (0.95) reuses that answer. The trace says which layer hit and the similarity.
4. **What is not cached**: refused answers, ungrounded answers, answers already from cache, and `web` route
   answers (fresh public data).
5. `put` stores the answer without `request_id`, `session_id` and `latency_ms`; `get` returns a copy with
   `cached=True`.
6. **Invalidation**: ingestion calls `c.cache.invalidate_tenant(tenant_id)` after every write; it deletes every
   key under `docthread:cache:<tenant>:`, exact and semantic.
7. **Backends**: `MemoryCacheBackend` (LRU, `DOCTHREAD_CACHE_MAX_ENTRIES`, expiry by an injectable clock) for one pod;
   `RedisCacheBackend` (`SETEX` values, one hash per semantic scope, `SCAN` for invalidation) when
   `DOCTHREAD_REDIS_URL` is set, so all API pods share hits.
8. Metrics: `docthread_cache_requests_total{result="hit"|"miss"}` counts lookups only, so the Grafana hit-rate panel
   (hits / all lookups) is correct. Which layer hit (exact or semantic, with the similarity) is in the trace.

### 2. Rate limiter (`src/docthread/performance/ratelimit.py`, class `RateLimiter`)

`RateLimiter(c).hit(key, limit=None, cost=1)` implements a **token bucket**: the bucket holds `limit` tokens
(`DOCTHREAD_RATE_LIMIT_PER_MINUTE` by default) and refills at `limit / 60` tokens per second. Each request takes one
token. When the bucket is empty it raises `RateLimited` (HTTP 429) with `retry_after_s` = seconds until one token
is back; the API sends it as `Retry-After`. A bucket allows short bursts up to `limit` but holds the average.
Keys are chosen by the caller, for example `user:<tenant>:<user>` for chat and `ip:<address>` for login.
`MemoryBuckets` is per process; `RedisBuckets` keeps `{tokens, ts}` in a Redis hash updated in a
`WATCH`/`MULTI` transaction, so every pod sees the same bucket. Refusals count in
`docthread_rate_limited_total{kind}`.

### 3. Tenant budgets (`src/docthread/performance/budget.py`, class `BudgetManager`, `BudgetPort`)

1. Table `usage_daily (tenant_id, day, tokens, cost_usd, requests)`, one row per tenant per UTC day.
2. `check(principal)` runs before any LLM call; when today's tokens reach `DOCTHREAD_TENANT_DAILY_TOKEN_BUDGET` or
   today's cost reaches `DOCTHREAD_TENANT_DAILY_COST_USD`, it raises `BudgetExceeded` (HTTP 429, code
   `budget_exceeded`) with `retry_after_s` until 00:00 UTC.
3. `record(principal, usage)` upserts the answer's `prompt_tokens + completion_tokens`, `cost_usd` and one request.
4. `limits(tenant_id)` lets a tenant owner override both limits in tenant settings
   (`AuthService.update_tenant_settings(owner, {"daily_token_budget": 500000})`).
5. `usage_summary(tenant_id, days=14)` returns `limits`, `today`, `today_share`, `totals` and a zero-filled
   `by_day` list for the admin dashboard chart.

### 4. Model routing (`src/docthread/performance/router.py`)

`choose_model(question, settings)` (or `ModelRouter(settings).choose(q)` for the reasons) scores complexity from
0 to 1: +0.35 long question (over 40 tokens) or +0.15 medium (over 20), +0.3 reasoning words (compare, analyse,
explain why, trade-offs, step by step...), +0.15 per extra sub-question (max +0.3), +0.2 long history. At or above
`DOCTHREAD_ROUTER_COMPLEXITY_THRESHOLD` (0.5) it picks `DOCTHREAD_ROUTER_STRONG_MODEL` (default: first fallback model),
else `DOCTHREAD_ROUTER_CHEAP_MODEL` (default: `DOCTHREAD_LLM_MODEL`). `estimate_cost(model, prompt, completion)` uses
`PRICES` to show the saving.

## Configuration

| Setting | Default | Meaning |
|---|---|---|
| `DOCTHREAD_CACHE_ENABLED` | `true` | Off swaps in `NullCache` |
| `DOCTHREAD_CACHE_TTL_S` | `3600` | Seconds a cached answer lives |
| `DOCTHREAD_SEMANTIC_CACHE_THRESHOLD` | `0.95` | Cosine needed for a semantic hit |
| `DOCTHREAD_SEMANTIC_CACHE_ENABLED` | `true` | Turn the semantic layer off (proposed) |
| `DOCTHREAD_CACHE_MAX_ENTRIES` | `2000` | LRU size of the memory backend (proposed) |
| `DOCTHREAD_REDIS_URL` | unset | Shared Redis for cache and rate limits |
| `DOCTHREAD_RATE_LIMIT_PER_MINUTE` | `60` | Default bucket size per key |
| `DOCTHREAD_TENANT_DAILY_TOKEN_BUDGET` | `2000000` | Tokens per tenant per UTC day (0 = no limit) |
| `DOCTHREAD_TENANT_DAILY_COST_USD` | `50.0` | USD per tenant per UTC day (0 = no limit) |
| `DOCTHREAD_ROUTER_CHEAP_MODEL` | `DOCTHREAD_LLM_MODEL` | Model for simple questions (proposed) |
| `DOCTHREAD_ROUTER_STRONG_MODEL` | first fallback | Model for complex questions (proposed) |
| `DOCTHREAD_ROUTER_COMPLEXITY_THRESHOLD` | `0.5` | Score that picks the strong model (proposed) |

## Try it

```bash
cd /home/user/docthread
PYTHONPATH=src python3 - <<'EOF'
from docthread.config import Settings
from docthread.container import DocThread
from docthread.core.models import Answer, Principal, Usage
from docthread.performance.router import route
c = DocThread(Settings(env="test", mode="mock", database_url="sqlite:///:memory:", rate_limit_per_minute=2))
m = Principal(user_id="u1", tenant_id="t1", role="member", groups=["public"])
c.cache.put("What is the late fee?", m, Answer(answer="2% of the unpaid balance [c_1]."))
print(c.cache.get("what is the late fee", m).trace[-1])
print(c.cache.get("What is the late fee for the bill?", m))
for i in range(3):
    try: print("left", c.rate_limiter.hit("user:t1:u1"))
    except Exception as e: print(type(e).__name__, e.retry_after_s)
c.budgets.record(m, Usage(prompt_tokens=1200, completion_tokens=300, cost_usd=0.0004))
print(c.budgets.usage_summary("t1", days=3)["by_day"][-1])
print(route("What is the late fee?", c.settings))
EOF
```

Expected (the day is today's date):

```text
{'step': 'cache', 'layer': 'exact'}
None
left 1
left 0
RateLimited 30
{'day': '2026-12-28', 'tokens': 1500, 'cost_usd': 0.0004, 'requests': 1}
RouteChoice(model='gpt-4o-mini', tier='cheap', complexity=0.0, reasons=('short, simple question',))
```

The second lookup misses: "for the bill" changes the meaning enough that the 0.95 similarity is not reached.

## Tests

`python3 -m pytest tests/unit/performance -q`: exact and semantic hits, strict threshold, tenant / group / admin
separation, invalidation (and that `t10` survives invalidating `t1`), TTL with a fake clock, what is not cached,
LRU bound, metrics, the Redis backend on fakeredis; token bucket refill and burst cap, custom limit and cost, one
bucket shared by two pods through Redis; token and cost budgets, per-tenant independence, reset at midnight,
tenant overrides, the zero-filled summary; routing; graceful degradation (doc 18).

## Production notes

- **Semantic cache risk**: two questions can be similar but need different answers ("late fee for residential"
  vs "for business"). Keep the threshold high (0.95+) and check hit samples. Real embedding models score
  paraphrases higher than the offline hash embedder.
- **Follow-up questions**: cache by the standalone question (after the memory rewrite), or skip the cache when
  the session has history, otherwise "what about it?" could hit another user's answer for the same words.
- **Memory backend per pod**: with several API pods, use Redis or hit rates fall and invalidation only reaches
  one pod.
- **Redis down**: cache and rate limits raise connection errors; the pipeline should treat cache errors as misses.
  Decide per environment whether rate limiting fails open (availability) or closed (protection).
- Budgets are checked before and recorded after a call, so concurrent requests can overshoot by a few answers.
  That is fine for daily budgets; use a reservation if you need hard limits.
- `PRICES` is a static table; update it when provider prices change, or costs on dashboards drift.

## Build on it

- [ ] Add a per-tenant `rate_limit_per_minute` override in tenant settings, like budgets.
- [ ] Add a `/v1/admin/cache` endpoint that shows hit rate and lets an admin flush their tenant's cache.
- [ ] Use the router inside the ask pipeline and add a Grafana panel of cost saved per day.
- [ ] Cache retrieval results (not only answers) keyed by query + filter, and measure the latency gain.

## Course mapping

Covers branch 15 (performance: caching, semantic caching, rate limiting, cost control) of the DocuMind RAG course
by krishnaik06/AIsystemdesign, extended with tenant-scoped cache keys, Redis-shared token buckets, daily tenant
budgets and cost-aware model routing.
