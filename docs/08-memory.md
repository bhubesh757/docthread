# 08 - Memory: chat sessions, history within a budget, summaries, follow-ups and user facts

DocThread keeps each conversation on the server, sends the model only the recent turns that fit a token budget plus a
summary of older ones, rewrites follow-up questions so search understands them, and can remember facts a user
asks it to keep.

## Where this sits

```mermaid
flowchart LR
    U[user question + session_id] --> S[session store<br/>c.sessions]
    S --> M[ConversationMemory.load<br/>recent turns within budget]
    M -->|older turns| SUM[summarize@v1<br/>cached on the session]
    M --> RW[standalone rewrite<br/>rewrite@v1]
    RW --> RET[retrieval, doc 04]
    M --> GEN[prompt history, doc 05]
    GEN --> APP[append user + assistant messages<br/>with sources and request_id]
    APP --> S
    F[(user_facts)] --> M
```

## Why

- The browser should not be the source of truth for a conversation: users switch devices, and the API, SDK, web
  app and MCP server all need the same history. So sessions live on the server.
- Models have a context limit and every token costs money. Sending a long chat in full is slow and expensive, so
  we keep the last few turns word for word and squeeze the rest into a summary.
- "How long can a customer stay on **it**?" means nothing to a search engine. Rewriting it into "How long can a
  customer stay on the Hardship Plan?" makes retrieval work for follow-ups.
- Sessions hold private conversations, so they must be strictly owned: a session belongs to one tenant **and**
  one user.

## How it works in DocThread

1. **Store** - `docthread.memory.store.build_session_store(c)` (available as `c.sessions`) picks a backend from
   `DOCTHREAD_SESSION_STORE`:
   - `sqlite` (default): `SQLSessionStore(c.db)` with tables `chat_sessions` and `chat_messages`. It uses the
     shared database helper, so it also works on Postgres when `DOCTHREAD_DATABASE_URL=postgresql://...`.
   - `redis`: `RedisSessionStore` (lazy `import redis`) with a hash per session, a list of messages and a sorted set
     per user for listing. Good when many API replicas share sessions.
   - `memory`: `MemorySessionStore`, for tests and single-process demos.
2. **Ownership** - every method takes the `principal` and checks `(tenant_id, user_id)`. Someone else's session
   raises `NotFound` (HTTP 404), not `Forbidden`, so an attacker cannot even learn that an id exists.
3. **Messages** keep `role`, `content`, `sources` (the citations), `request_id` and `created_at`. The first user
   message becomes the session title (60 characters max). The API routes in `src/docthread/api/routers/sessions.py`
   call `create`, `list`, `get(..., include_messages=True)` and `delete`.
4. **Loading history** - `ConversationMemory(c).load(session_id, principal)` (`c.memory`) returns a
   `MemoryContext(text, turns, summary, usage)`:
   - walks messages from newest to oldest and keeps them while they fit 70% of `DOCTHREAD_HISTORY_TOKEN_BUDGET`;
   - citation markers like `[c_1a2b3c4d5e6f]` are removed first (`clean()`), they cost tokens and mean nothing later;
   - everything older is summarised with prompt `summarize@v1` (task `summarize`). The summary and how many
     messages it covers (`summary_upto`) are saved on the session, so the next question reuses it, and only new
     overflow is added to it (incremental summary). The summary is capped at 30% of the budget;
   - `context(session_id, principal)` is the short form: `(history_text, history_list)`.
5. **Follow-up rewrite** - `standalone(question, turns)` calls prompt `rewrite@v1` (task `rewrite`) only when there
   is history; without history it returns the question unchanged and spends nothing.
6. **Long-term facts** - table `user_facts (id, tenant_id, user_id, fact, created_at)` with `add_fact`,
   `list_facts`, `delete_fact`. Facts are only added explicitly (never guessed), limited to 300 characters and 50
   per user, and prefixed to the history as "Known facts about the user: ...".
7. **In the pipeline** (`src/docthread/agents/graph.py`): the `memory` step loads the context and rewrites the
   question; the `remember` step creates the session if the request did not name one (the id is chosen at the
   start, so the stream's first `meta` event already contains it) and appends the user and assistant messages.
   Follow-up questions in a session with history skip the answer cache, because "what about it?" means different
   things in different chats.

## Configuration

| Setting | Default | What it does |
|---|---|---|
| `DOCTHREAD_SESSION_STORE` | `sqlite` | `sqlite`, `redis` or `memory` |
| `DOCTHREAD_DATABASE_URL` | `sqlite:///./.docthread/docthread.db` | Where the sqlite backend keeps sessions (Postgres URLs work too) |
| `DOCTHREAD_REDIS_URL` | unset | Needed for `DOCTHREAD_SESSION_STORE=redis` |
| `DOCTHREAD_HISTORY_TOKEN_BUDGET` | `1200` | Tokens of history sent to the model (70% recent turns, 30% summary) |
| `DOCTHREAD_SESSION_TTL_S` | unset | *Proposed setting*: expire idle Redis sessions after this many seconds |

## Try it

```bash
cd /home/user/docthread
export PYTHONPATH=src DOCTHREAD_DATA_DIR=/tmp/docthread-demo
python -m docthread seed-demo
python -m docthread ask "What is the Hardship Plan?"            # note "session_id": "ses_..." in the output
python -m docthread ask "How long can a customer stay on it?" --session ses_...   # paste the id
```

Expected for the second question: an answer that mentions "up to 2 years", and in `trace` a `memory` step like

```json
{"step": "memory", "turns": 2, "summarised": false, "query": "How long can a customer stay on it (about hardship plan)?"}
```

(the offline FakeLLM appends the topic; a real model writes a natural standalone question). Over HTTP:

```bash
curl -s -X POST localhost:8000/v1/sessions -H "Authorization: Bearer $TOKEN"
curl -s localhost:8000/v1/sessions/ses_... -H "Authorization: Bearer $TOKEN"   # messages with sources
```

## Tests

`python3 -m pytest tests/unit/memory -q`:

- `test_session_lifecycle` and `test_sessions_are_private` run against all three backends (Redis via `fakeredis`).
- `test_recent_turns_fit_budget_and_older_are_summarised` - budget respected, summary cached and extended.
- `test_follow_up_rewrite`, `test_user_facts`, `test_clean_strips_citation_markers`.
- `tests/unit/agents/test_pipeline.py::test_session_created_and_follow_up_rewritten` and
  `test_other_users_session_is_not_found` check the pipeline side.

## Production notes

- **Privacy**: chat history is personal data. Deleting a session removes its messages. Add a retention job (doc 17
  workers) if your policy says "delete after N days", or use Redis with `DOCTHREAD_SESSION_TTL_S`.
- **PII**: the pipeline stores the question *after* the input guardrail, so redacted text (for example a phone
  number replaced by `[PHONE]`) is what lands in the database.
- **Summary drift**: a summary of a summary loses detail. Names, numbers and decisions are kept by the prompt, but
  for very long chats consider starting a new session.
- **Scaling**: SQLite is fine for one replica. With several API pods use Postgres or Redis, otherwise each pod sees
  different sessions.
- **Failure mode**: if the summary call fails, the cached summary (or none) is used and the chat continues.

## Build on it

- [ ] Add `POST /v1/memory/facts` and `GET/DELETE` routes that call `c.memory.add_fact/list_facts/delete_fact`.
- [ ] Let users rename a session (`PATCH /v1/sessions/{id}` with a new title).
- [ ] Export a session as Markdown with its citations.
- [ ] Measure how often follow-ups are rewritten and whether answers improve, using `docthread eval` with a
      multi-turn dataset.

## Course mapping

Covers branch **08 - memory** (server-side sessions, short-term window, summarisation, follow-up rewriting,
long-term facts) of the DocuMind course by krishnaik06 (krishnaik06/AIsystemdesign). The code here is DocThread's own
implementation.
