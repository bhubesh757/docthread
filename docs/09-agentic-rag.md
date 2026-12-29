# 09 - Agentic RAG: the ask pipeline, routing, tools and the ReAct agent

Every question goes through one LangGraph state machine that checks budgets and guardrails, reuses cached
answers, loads memory, picks a route (documents, SQL, web, calculator, chat or a ReAct agent), checks the answer
and records usage, and it can stream each step to the browser.

## Where this sits

```mermaid
flowchart TD
    IN[question] --> ST[start<br/>check session owner] --> BU[budget check] --> IG[input guard]
    IG -->|blocked| ERR[GuardrailBlocked 400]
    IG --> CL{cache lookup}
    CL -->|hit| REM
    CL -->|miss| MEM[memory + follow-up rewrite] --> RT{route}
    RT --> D[documents<br/>transform, hybrid, rerank, CRAG, screen, generate]
    RT --> SQL[sql<br/>read-only text-to-SQL]
    RT --> W[web<br/>search, screen, generate]
    RT --> C[calculator<br/>safe AST]
    RT --> CH[chat]
    RT --> AG[agent<br/>ReAct, max 5 steps]
    D & SQL & W & C & CH & AG --> OC[output check<br/>grounding] --> CP[cache put] --> REM[remember<br/>session messages] --> REC[record<br/>budget + metrics]
```

## Why

- Not every question is a document question. "How many outages per region?" needs a database, "what is 15% of
  240?" needs arithmetic, "hello" needs nothing. Sending all of them through RAG wastes money and gives worse
  answers.
- A **state graph** makes the order of safety steps explicit and testable: the budget is checked before any LLM
  call, the input guard runs before the cache (so a blocked prompt can never be answered from cache), and the
  output check runs before anything is cached or stored.
- An **agent** can chain tools ("search the policy, then compute the fee"), but agents loop and wander, so DocThread
  only uses one when you ask for it (`options.route = "agent"`) and caps it at 5 read-only steps.

## How it works in DocThread

1. **Entry points** - `docthread.agents.graph.AskPipeline(c)`, available as `c.pipeline`:
   - `ask(question, principal, session_id=None, options=None) -> Answer`
   - `stream(question, principal, session_id=None, options=None) -> Iterator[{"event", "data"}]`
   Both run the same compiled `StateGraph(AskState)`. `stream()` uses LangGraph's `stream_mode=["custom", "values"]`:
   nodes push events with `get_stream_writer()`, and the wrapper yields `meta` first and `sources` + `done` last,
   exactly as in `docs/dev/API_CONTRACT.md`:
   `meta {request_id, session_id}` -> `route {route, reason}` -> `retrieval {count, queries}` -> `token {text}`* ->
   `sources {citations}` -> `done {Answer}`; on any `DocThreadError` a single `error {code, message}` instead.
2. **Steps** (each node is wrapped by `_timed()`, which adds `{"step", "ms", ...}` to `Answer.trace` and observes
   `docthread_stage_duration_seconds{stage=<step>}`):
   - `start` - if a `session_id` was given, `c.sessions.get()` checks it belongs to this user (else 404). If not,
     a new id was already chosen so `meta` can carry it; the session row is created in `remember`.
   - `budget` - `c.budgets.check(principal)` raises `BudgetExceeded` (429) when the tenant's daily tokens or cost
     are spent.
   - `input_guard` - `c.guards.check_input()`; not allowed -> `GuardrailBlocked` with `reasons` and `categories`.
     Allowed -> the possibly redacted text is used from here on.
   - `cache_lookup` - `c.cache.get()` unless the session already has history or the request sets options that
     change the answer. A hit skips straight to `remember`.
   - `memory` - `c.memory.load()` + `c.memory.standalone()` (doc 08).
   - `route` - `options.route` wins; otherwise prompt `route@v1` (task `route`) classifies the question. Unknown
     routes become `documents`; `web` becomes `documents` unless web search is on (`DOCTHREAD_WEB_SEARCH_ENABLED` or
     `options.web`).
   - **routes**:
     - `documents` - `CorrectiveRAG(c).run()` (transform, hybrid, rerank, grade, retry, web fallback; doc 04), then
       `c.guards.screen_retrieved()`, then `c.answerer.generate()` or `.stream()` (doc 05).
     - `sql` - `c.sql_tool.run()` (`src/docthread/agents/sql.py`). The model writes SQL with prompt `sql@v1`;
       `validate_sql()` parses it with **sqlglot** and allows exactly one `SELECT` over allowlisted tables, with no
       `INSERT/UPDATE/DELETE/DROP/ATTACH/PRAGMA`, no other schemas and no `load_extension`; `LIMIT 200` is
       enforced. `run_readonly()` opens SQLite with `?mode=ro` and a progress handler stops queries after 5 s. The
       answer is described from the rows (numbers come straight from the database) and cited as
       `table outages`. A rejected query becomes a polite refusal listing the tables; a missing database falls
       back to `documents`. Tenant-uploaded tables are added when `docthread.multimodal.tables.tenant_tables_db` exists.
     - `web` - `web_chunks()` (`src/docthread/agents/web.py`): `FakeWebSearch` in mock mode, Tavily when
       `TAVILY_API_KEY` is set, DuckDuckGo HTML otherwise. Results become chunks with `metadata.origin = "web"`,
       are screened like documents and answered with the same prompt.
     - `calculator` - `extract_expression()` + `safe_eval()` (`src/docthread/agents/calculator.py`): Python `ast`
       with an allowlist (numbers, `+ - * / // % **`, parentheses, `abs round min max sqrt`), exponent <= 100,
       200 characters max, no names or attributes, never `eval()`.
     - `chat` - prompt `chat@v1`, no retrieval.
     - `agent` - `ReActAgent(c).run()` (`src/docthread/agents/react.py`) with tools `search_documents`,
       `list_documents`, `run_sql`, `calculator`, all read-only. The model answers each step with JSON
       (`{"action", "input"}` or `{"final_answer", "citations"}`, prompt `react@v1`); tool errors become
       observations; at most 5 tool calls. Under FakeLLM the agent takes a deterministic path (router rules pick
       one tool, then it answers).
   - `output_check` - `c.guards.check_output()`; if the guardrails package is not installed, `grounding_score()`
     computes the share of answer sentences with >= 30% word overlap with the cited chunks.
   - `cache_put` - only grounded, non-refused answers, and only when the lookup was allowed.
   - `remember` - creates the session if needed and appends the user and assistant messages with citations and
     `request_id`.
   - `record` - `c.budgets.record()`, `record_usage()` (tokens and cost per tenant), `docthread_answers_total{route,
     outcome}` and `docthread_ask_duration_seconds{route}`.
3. **Platform parts** (`c.guards`, `c.cache`, `c.budgets`) are reached through `AskPipeline._port()`. If a package
   is missing (`ImportError`) the pipeline uses `NullGuardrails`, `NullCache` or `NullBudget` from
   `docthread.core.contracts`, so each layer can be developed and tested alone.
4. **Request id** - taken from the request context set by the API middleware (`request_id_var`), or generated, and
   returned as `Answer.request_id` and in the `meta` event. Use it to find the request in logs and to send
   feedback.

## Configuration

| Setting | Default | What it does |
|---|---|---|
| `DOCTHREAD_WEB_SEARCH_ENABLED` | `false` | Allows the `web` route and the CRAG web fallback (per request: `options.web`) |
| `DOCTHREAD_SQL_ROUTE_DB` | `./data/sample/brightvale.db` | SQLite file for the `sql` route (auto-created in mock mode) |
| `DOCTHREAD_SQL_ALLOWED_TABLES` | `customers, outages, bills` | *Proposed setting*: allowlist for the main SQL db |
| `DOCTHREAD_WEB_SEARCH_PROVIDER` | `auto` | *Proposed setting*: `auto`, `tavily`, `duckduckgo`, `fake` |
| `TAVILY_API_KEY` | unset | Secret for Tavily (environment only, never in code) |
| `DOCTHREAD_GUARDRAILS_ENABLED` / `DOCTHREAD_CACHE_ENABLED` | `true` / `true` | Turn the platform steps off (Null versions) |
| `DOCTHREAD_GROUNDING_THRESHOLD` | `0.35` | Below this the answer is `grounded=false` and is not cached |

Per request (`POST /v1/chat` `options`): `route` (one of the six), `top_k` (1-50), `transform`, `prompt`
(`answer@...` only), `web`, `filters` (`sources`, `file_types`, `page_min`, `page_max`).

## Try it

```bash
cd /home/user/docthread
export PYTHONPATH=src DOCTHREAD_DATA_DIR=/tmp/docthread-demo
python -m docthread seed-demo                                  # also builds brightvale.db (python -m docthread.agents.sql_seed)
python -m docthread ask "How many outages per region?"
python -m docthread ask "What is (12 + 3) * 4?"
```

Expected:

```json
{"answer": "Found 5 rows: region=West, outages=17; region=East, outages=16; region=North, outages=11; ...",
 "citations": [{"source": "brightvale.db:outages", "label": "table outages",
                "quote": "SELECT region, COUNT(*) AS outages FROM outages GROUP BY region ORDER BY outages DESC LIMIT 200"}],
 "route": "sql", ...}
{"answer": "(12 + 3) * 4 = 60", "route": "calculator", ...}
```

Watch the events of a stream from Python:

```python
from docthread.container import get_container
from docthread.core.models import Principal
c = get_container()
p = Principal(user_id="me", tenant_id="default", groups=["public"])
for ev in c.pipeline.stream("How much is the late fee?", p):
    print(ev["event"], str(ev["data"])[:60])
```

You see `meta`, `route`, `retrieval`, many `token`s, `sources`, `done`. Try `options={"route": "agent"}` and read
`done["trace"]` to see the agent's steps.

## Tests

`python3 -m pytest tests/unit/agents -q`:

- `test_ask_routes` and `test_stream_event_order_for_each_route` - every route, ask and stream, exact event order.
- `test_second_ask_is_cached` - second ask comes from the cache with no LLM call; refused answers and follow-ups
  are not cached.
- `test_guard_blocks_input`, `test_guards_screen_redact_and_check_output`, `test_budget_exceeded`,
  `test_missing_platform_modules_fall_back_to_null` - safety steps with stub objects.
- `test_tools.py` - calculator safety, SQL validator (rejects DROP, UPDATE, ATTACH, PRAGMA, multiple statements,
  unknown tables), read-only connection, 5-second stop, seed determinism, web backends.
- `test_react_loop_with_scripted_model`, `test_react_stops_after_max_steps` - the ReAct loop.

## Production notes

- **SQL safety is layered**: validation (sqlglot), allowlist, read-only file handle, row limit and timeout. Keep the
  demo database separate from any real system; for Postgres, use a read-only role with access to views only.
- **Agents cost more**: each step is an LLM call. Watch `docthread_answers_total{route="agent"}` and the token
  dashboard, and keep the agent opt-in.
- **Web results are untrusted**: they pass through `screen_retrieved` like documents and are cited by URL. Keep the
  web route off for tenants who must stay inside their own data.
- **Streaming**: tokens go out before the output check; the `done` event carries the checked answer.
- **Errors**: `GuardrailBlocked` 400, `BudgetExceeded` 429, `NotFound` 404 (other people's sessions),
  `ValidationFailed` 422 (bad options), `ProviderError` 502. In a stream they arrive as one `error` event.

## Build on it

- [ ] Add a `ticket_lookup` read-only tool to the ReAct agent that reads a made-up tickets table.
- [ ] Route with embeddings instead of an LLM call: embed a few example questions per route and pick the nearest.
- [ ] Add a "human approval" node before any future write tool, using LangGraph interrupts.
- [ ] Show the `route` and `trace` steps in the web app as a timeline under each answer.

## Course mapping

Covers branch **09 - agentic RAG** (routing, tools, SQL and web tools, Corrective RAG, ReAct agents, LangGraph) and
the generation/streaming hand-off of branch 05 of the DocuMind course by krishnaik06 (krishnaik06/AIsystemdesign).
The code here is DocThread's own implementation.
