# 18 - Reliability: retries, circuit breakers, model fallback, timeouts and graceful degradation

When an LLM provider is slow or down, DocThread retries briefly, stops hammering a broken provider, falls back to the
next model, and, if every model is down, still answers with cached answers or the relevant sources instead of
an error page.

## Where this sits

```mermaid
flowchart LR
    P[AskPipeline] --> RL[ResilientLLM.complete<br/>src/docthread/providers/llm.py]
    RL --> M1[model 1<br/>retry + CircuitBreaker]
    M1 -- ProviderError / CircuitOpen --> M2[model 2<br/>retry + CircuitBreaker]
    M2 -- all failed --> D[degraded_answer<br/>src/docthread/performance/degrade.py]
    D --> C{cache hit?}
    C -- yes --> A1[cached answer]
    C -- no --> A2["service degraded" + top sources]
    subgraph breaker [CircuitBreaker states]
      CL[closed] -- N failures in a row --> OP[open]
      OP -- cooldown passed --> HO[half-open]
      HO -- success --> CL
      HO -- failure --> OP
    end
```

## Why

Remote models fail in ordinary ways: timeouts, 429 rate limits, 5xx errors, regional outages. Without care:

- every user request waits the full timeout on a dead provider, and worker threads pile up (one outage becomes a
  full platform outage);
- naive retries from every pod at the same moment hit the recovering provider together (a "thundering herd");
- users see a 500 page even when DocThread could have shown them the right documents.

Retries handle short blips, circuit breakers handle long outages, a fallback chain handles a single provider
being down, and graceful degradation handles everything being down.

## How it works in DocThread

### 1. Retry with full jitter (`src/docthread/providers/reliability.py`, `retry`)

`retry(fn, attempts=3, base_delay=0.25, max_delay=4.0, retry_on=(ProviderError, TimeoutError, ConnectionError))`
calls `fn`; on a retryable error it sleeps `random.uniform(0, min(max_delay, base_delay * 2**attempt))` and tries
again. This is **exponential backoff with full jitter**: the ceiling doubles each attempt (0.25 s, 0.5 s, 1 s...)
and the actual wait is random below it, so a fleet of clients spreads out. `CircuitOpen` is never retried (the
breaker already said "do not call"). After the last attempt the last error is raised. `sleep` is injectable so
tests run instantly.

### 2. Circuit breaker (`CircuitBreaker`)

- **closed** (normal): calls go through; each failure adds to `failures`, a success resets it to 0.
- **open**: after `failure_threshold` (5) failures in a row, `opened_at` is set; every call raises `CircuitOpen`
  (HTTP 503, code `circuit_open`) immediately, without touching the provider, for `cooldown_s` (30 s).
- **half-open**: once the cooldown has passed, calls are allowed again as a test. One success closes the breaker;
  one failure re-opens it for another cooldown.

The clock is injectable (`clock=`), which is how the tests move time forward.

### 3. Fallback chain (`ResilientLLM` in `src/docthread/providers/llm.py`)

`build_llm(settings)` builds `ResilientLLM([DOCTHREAD_LLM_MODEL, *DOCTHREAD_LLM_FALLBACK_MODELS])`, each model with its own
breaker. `complete(messages, ...)` tries model 1 as `retry(breaker.call(model.complete))` with
`DOCTHREAD_LLM_MAX_RETRIES + 1` attempts; on `ProviderError` or `CircuitOpen` it moves to model 2, and so on. If all
fail it raises `ProviderError("all models failed", details={"errors": [...]})`. `last_model` records which model
answered (use it for cost and the `usage.model` field). `stream()` skips models whose breaker is open and falls
back only if a model fails **before the first token**. A failure after tokens were sent propagates to the
caller (the user already saw part of the answer), and the API turns it into an `error` SSE event. Note that
`stream()` reads the breaker state but does not record failures in it; only `complete()` trips breakers.

### 4. Timeouts

Every HTTP provider client gets `httpx.Client(timeout=DOCTHREAD_LLM_TIMEOUT_S)` (30 s). A timeout raises
`httpx.HTTPError`, which the provider turns into `ProviderError`, so it is retried and counted by the breaker
like any other failure. Keep the timeout well below your ingress / load-balancer timeout (often 60 s), or the
proxy cuts the connection first and the user sees a 504 with no explanation.

### 5. Graceful degradation (`src/docthread/performance/degrade.py`)

- `llm_degraded(llm)` is true when every breaker in the chain is open: the pipeline can skip the LLM at once.
- `degraded_answer(c, question, principal, chunks=None)` first tries `c.cache.get` (cache-only answer, marked
  `cached=True` with a `degraded` trace step); otherwise it returns `DEGRADED_MESSAGE` ("The AI service is
  temporarily degraded...") with up to three of the retrieved chunks as citations, `refused=True`. Retrieval
  needs no LLM when the query transform is off, so users still get their sources.
- It counts `docthread_answers_total{outcome="degraded" | "degraded_cache"}` for the dashboard.

### 6. Per-user rate limits

The token-bucket `RateLimiter` (doc 15) is also a reliability tool: it keeps one client from consuming every
worker and every provider rate-limit token, so other tenants keep working during a traffic spike. 429 responses
carry `Retry-After`, and the SDK honours it.

## Configuration

| Setting | Default | Meaning |
|---|---|---|
| `DOCTHREAD_LLM_MODEL` | `gpt-4o-mini` | First model in the chain |
| `DOCTHREAD_LLM_FALLBACK_MODELS` | `[]` | JSON list of models to try next, e.g. `["gpt-4o","claude-haiku"]` |
| `DOCTHREAD_LLM_MAX_RETRIES` | `2` | Retries per model (so 3 attempts) |
| `DOCTHREAD_LLM_TIMEOUT_S` | `30` | HTTP timeout per call |
| `DOCTHREAD_RATE_LIMIT_PER_MINUTE` | `60` | Requests per user per minute |
| `DOCTHREAD_CACHE_ENABLED` | `true` | Needed for cache-only answers in degraded mode |

Breaker threshold (5) and cooldown (30 s) are constructor arguments of `ResilientLLM`; see the proposed settings
in the final report of this area.

## Try it

```bash
cd /home/user/docthread
PYTHONPATH=src python3 - <<'EOF'
from docthread.core.errors import ProviderError
from docthread.providers.llm import FakeLLM, ResilientLLM
from docthread.providers.reliability import CircuitBreaker
t = [0.0]
b = CircuitBreaker("demo", failure_threshold=2, cooldown_s=30, clock=lambda: t[0])
def boom(): raise ProviderError("down")
for _ in range(2):
    try: b.call(boom)
    except ProviderError: pass
print(b.state)
t[0] += 31; print(b.state)
print(b.call(lambda: "ok"), b.state)
class Down(FakeLLM):
    name = "primary"
    def complete(self, *a, **k): raise ProviderError("primary down")
llm = ResilientLLM([Down(), FakeLLM()], max_retries=1, sleep=lambda s: None)
print(llm.complete([{"role": "user", "content": "hello"}], task="chat").text, "| served by", llm.last_model)
EOF
```

Expected:

```text
open
half-open
ok closed
Hello! Ask me anything about your documents and I'll answer with sources. | served by fake
```

## Tests

`tests/unit/performance/test_perf_limits.py::test_llm_degraded_and_degraded_answer` opens a breaker with a
failing `FakeLLM`, checks `llm_degraded`, the degraded message, and the cache-only answer. Rate-limit tests are in
the same file. Retry and breaker unit tests belong with the providers spine.

## Production notes

- **Metrics gap**: `docthread_circuit_state` and `docthread_llm_fallbacks_total` are defined in
  `src/docthread/observability/metrics.py` but `ResilientLLM` does not update them yet; until it does, alert on
  `docthread_answers_total{outcome="degraded"}` and on 5xx rates.
- **Breaker per pod**: each pod has its own breakers, so a fleet of 10 pods still sends 10 x threshold failing
  calls before every breaker opens. That is acceptable; a shared breaker in Redis is rarely worth the coupling.
- **Half-open lets every concurrent call through** in this implementation. Under heavy load, limit the probe to
  one call (a flag set under the lock) so a still-broken provider does not get a burst.
- **Retry budgets**: retries multiply load (3 attempts x 2 models = up to 6 calls). Keep retries low and never
  retry non-idempotent tool actions.
- **Fallback models answer differently**: run the evaluation set (doc 12) against each fallback model, and keep
  prompts compatible with all of them.
- Do not retry 4xx errors other than 408/429 in new providers; they will not succeed on retry.

## Build on it

- [ ] Update `CIRCUIT_STATE` and `LLM_FALLBACKS` inside `ResilientLLM` and add a Grafana panel for them.
- [ ] Make the half-open state allow a single probe call and write a concurrency test for it.
- [ ] Wire `degraded_answer` into the ask pipeline's `ProviderError` handler and test it end to end through the API.
- [ ] Add a chaos test: a provider that fails 50% of calls at random, and assert the error rate users see.

## Course mapping

Extends branch 15 (performance) and branch 06 (API) of the DocuMind RAG course by krishnaik06/AIsystemdesign with
the reliability patterns production RAG needs: retries with full jitter, circuit breakers, model fallback chains,
timeouts and graceful degradation.
