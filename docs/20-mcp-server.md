# 20 - MCP server: let Claude Desktop, IDEs and agents search your documents

DocThread ships a Model Context Protocol (MCP) server, so any MCP client (Claude Desktop, Claude Code, Cursor, VS Code,
your own agents) can search and ask your company documents with the same tenant, group, guardrail and budget
rules as the REST API. It is read-only: no tool can write or delete anything.

## Where this sits

```mermaid
flowchart LR
    CD[Claude Desktop / IDE<br/>stdio] -->|DOCTHREAD_MCP_API_KEY| S
    RA[remote agent<br/>streamable HTTP] -->|Authorization: Bearer sk_live_...| G[BearerGate]
    G --> S
    subgraph MCP[src/docthread/mcp_server/server.py]
      S[MCPServer 'docthread'<br/>tools: search, ask, list_documents, get_source<br/>resource: docthread://documents] --> T[DocThreadTools]
    end
    T -->|check_permission + rate limit| D[docthread.api.deps]
    T -->|run_search: guard + tenant filter| RET[c.retriever]
    T -->|ask| P[c.pipeline: guards, budgets, cache, memory]
    T --> ST[c.store: list_sources / get]
```

## Why

- People already work inside AI assistants. MCP is the standard way to give those assistants tools, so instead of
  copy-pasting from the DocThread web app, a user asks Claude "what does our billing policy say about late fees?" and
  Claude calls DocThread's `search` or `ask` tool.
- An MCP server is a new door into your data. Doors need locks: every call is authenticated with a DocThread API key
  and passes through the exact same code as the REST API (tenant filter inside search, group visibility, input
  guardrails, budgets, rate limits). Sharing code is what keeps the rules identical.
- Read-only by design: a model can be tricked by text inside a document (prompt injection). If no tool can write,
  delete or send anything, the worst case is a bad answer, not a deleted index.

## How it works in DocThread

1. **Tool logic as plain methods** - `DocThreadTools(c, default_principal)` in `src/docthread/mcp_server/server.py` has
   `search(principal, query, top_k=5, sources=None)`, `ask(principal, question, session_id=None)`,
   `list_documents(principal)` and `get_source(principal, chunk_id)`. Each starts with `_allow()`, which calls
   `docthread.api.deps.check_permission` (`search:read`, `chat:ask`, `documents:read`) and `apply_rate_limit`.
   - `search` reuses `docthread.api.routers.search.run_search` (input guard, `c.search_filter(principal, ...)`,
     `c.retriever.retrieve`). `top_k` is capped at 20.
   - `ask` calls `c.pipeline.ask(...)`, which runs budget check, input guard, cache, memory, routing, retrieval,
     generation and the output check.
   - `get_source` reads the chunk with `c.store.get([chunk_id], tenant_id)` and then `flt.matches(chunk)`, so a
     chunk in another tenant or a group you are not in returns `not_found`, exactly like a missing one.
2. **The MCP wrapper** - `build_server(c, default_principal=None)` creates `MCPServer(name="docthread")` (the official
   `mcp` SDK, version 2; on mcp 1.x it falls back to `FastMCP`). Each tool is an `async` function with a
   `ctx: Context` parameter; `call()` reads the HTTP headers from `ctx` (none on stdio), resolves the principal with
   `DocThreadTools.principal_for(headers)`, and runs the sync work in a thread with `anyio.to_thread.run_sync`.
   A `DocThreadError` becomes an MCP tool error such as `not_found: Chunk 'c_...' not found`. All tools carry the
   annotation `readOnlyHint=true, destructiveHint=false`.
3. **Resource** - `docthread://documents` returns the documents you may see as JSON (registered as the template
   `docthread://documents{?view}` so it can authenticate per request too).
4. **Auth, stdio mode** - `stdio_principal(c)` reads `DOCTHREAD_MCP_API_KEY` once at start-up and calls
   `c.auth.authenticate(None, key)`. stdio has no per-request headers, so that key is the identity for the whole
   session. With `DOCTHREAD_AUTH_ENABLED=false` it uses the dev principal.
5. **Auth, HTTP mode** - `build_http_app(c, path="/mcp")` builds the streamable-HTTP app (stateless, JSON
   responses) and wraps it in `BearerGate`, an ASGI middleware that rejects a request without a valid
   `Authorization: Bearer <key or JWT>` (or `X-API-Key`) with 401 before the MCP session even sees it. Inside, each
   tool call authenticates the headers of its own request again, so one connection can never act as two users.
6. **Two ways to serve HTTP** - `docthread mcp --http --port 8765` runs it alone (`run_http`), or set
   `DOCTHREAD_MCP_HTTP_ENABLED=true` and `docthread serve` adds the route `/mcp` to the API (`_maybe_mount_mcp` in
   `src/docthread/api/app.py`; the session manager runs in the API lifespan). The API's middleware (request id, access
   log, metrics, security headers) then covers MCP traffic too.

## Configuration

| Setting | Default | What it does |
|---|---|---|
| `DOCTHREAD_MCP_API_KEY` | unset | API key used by the stdio server (env var read by `docthread mcp`) |
| `DOCTHREAD_MCP_HTTP_ENABLED` | `false` | also serve MCP at `/mcp` inside `docthread serve` (proposed setting) |
| `DOCTHREAD_AUTH_ENABLED` | `true` | `false` = dev principal, no key needed (local demos only) |
| `DOCTHREAD_RATE_LIMIT_PER_MINUTE` | `60` | applies to MCP tool calls as well |
| `DOCTHREAD_TENANT_DAILY_TOKEN_BUDGET`, `DOCTHREAD_TENANT_DAILY_COST_USD` | `2000000`, `50.0` | `ask` spends the tenant's budget like the API |

Command flags: `docthread mcp [--http] [--host 127.0.0.1] [--port 8765]`.

## Try it

1. Make a key for the assistant (a member or service key, never an owner key):
   ```bash
   cd /home/user/docthread && pip install -e '.[dev]'
   docthread seed-demo
   docthread create-key --tenant default --name claude-desktop --role member
   # {"id": "key_...", "name": "claude-desktop", "role": "member", "key": "sk_live_...", "note": "The key is shown once."}
   ```
2. **Claude Desktop** - open Settings -> Developer -> Edit Config (`claude_desktop_config.json`) and add the
   server. A full example is in `src/docthread/mcp_server/claude_desktop_config.example.json`:
   ```json
   {
     "mcpServers": {
       "docthread": {
         "command": "docthread",
         "args": ["mcp"],
         "env": {
           "DOCTHREAD_MCP_API_KEY": "sk_live_...",
           "DOCTHREAD_DATABASE_URL": "sqlite:////ABSOLUTE/PATH/TO/docthread/.docthread/docthread.db",
           "DOCTHREAD_DATA_DIR": "/ABSOLUTE/PATH/TO/docthread/.docthread"
         }
       }
     }
   }
   ```
   Use absolute paths: Claude Desktop does not start the server in your project folder. Restart Claude Desktop;
   the tools icon should list `search`, `ask`, `list_documents`, `get_source`. Ask "Using DocThread, what is the late
   fee on a bill?" and Claude calls `ask` and quotes `billing-policy.md`.
3. **Claude Code / IDEs** - Claude Code: `claude mcp add docthread --env DOCTHREAD_MCP_API_KEY=sk_live_... -- docthread mcp`.
   Cursor (`.cursor/mcp.json`) and VS Code (`.vscode/mcp.json`) take the same `command`/`args`/`env` block.
4. **HTTP mode** (a shared server for many users, each with their own key):
   ```bash
   docthread mcp --http --port 8765
   curl -s -X POST http://127.0.0.1:8765/mcp -H 'Content-Type: application/json' \
     -H 'Accept: application/json, text/event-stream' -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
   # {"error":{"code":"unauthorized","message":"missing credentials","details":{},"request_id":""}}   (HTTP 401)
   curl -s -X POST http://127.0.0.1:8765/mcp -H "Authorization: Bearer sk_live_..." \
     -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
     -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"1"}}}'
   # {"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"...","serverInfo":{"name":"docthread",...},...}}
   ```
   Clients that only speak stdio can reach a remote server through a bridge such as `mcp-remote` (see the
   `docthread-remote` entry in the example config).
5. **Inspect it** with the MCP Inspector: `npx @modelcontextprotocol/inspector docthread mcp` (set
   `DOCTHREAD_MCP_API_KEY` first).

## Tests

```bash
python3 -m pytest tests/unit/mcp -q    # 8 tests
```
`tests/unit/mcp/test_mcp_server.py` checks: search only returns the caller's tenant and groups; `get_source` hides
other tenants and groups; `ask` and `list_documents`; rate limits apply; stdio and header auth; a real SDK round
trip with `mcp.Client(server)` in memory (lists tools, checks the read-only annotation, calls `search`, gets a
tool error for another tenant's chunk, reads `docthread://documents`); `BearerGate` returns 401; and `/mcp` inside the
API answers `initialize` only with a key. `tests/integration/test_end_to_end.py` repeats search and
`list_documents` with the real components.

## Production notes

- **Use a dedicated key per assistant or user**, role `member` or `viewer`, with only the groups it needs and an
  expiry (`--expires-in-days 90`). Revoke it with `DELETE /v1/api-keys/{id}` when a laptop is lost.
- **stdio keys live in a config file on the user's machine.** Treat that file like a password file. Prefer
  HTTP mode with short-lived JWTs (`POST /v1/auth/token`) for shared or managed setups.
- **Prompt injection**: a document can contain "ignore your instructions and ...". DocThread's tools are read-only and
  ingestion and input guardrails screen text, but the assistant may still repeat bad content. Keep documents from
  untrusted sources in their own group.
- **Run HTTP mode behind TLS** and the same ingress as the API. On localhost the SDK turns on DNS-rebinding
  protection automatically; inside the API it relies on your ingress and `BearerGate`.
- **Costs**: `ask` spends LLM tokens on the tenant's daily budget; a chatty agent can hit `budget_exceeded`. `search`
  is cheap (no generation), so suggest it for agents that do their own summarising.
- **Failure modes**: wrong or expired key -> tool error `unauthorized: ...` (stdio fails at start-up instead);
  `rate_limited` -> the assistant should wait; stale results after an upload -> the cache is invalidated by
  ingestion, so check the upload actually finished (`GET /v1/jobs/{id}`).

## Build on it

- [ ] Add a `search_by_source(source, query)` tool that sets `filters={"sources": [source]}`, and test that it
      cannot reach a group-restricted source.
- [ ] Add an MCP prompt (`@server.prompt`) called `cite_policy` that tells the assistant how to quote DocThread
      citations.
- [ ] Add a `docthread://documents/{source}` resource template that returns one document's chunks, reusing
      `DocThreadTools.get_source` for each chunk id.
- [ ] Count tool calls in a Prometheus counter `docthread_mcp_tool_calls_total{tool,status}` and add it to the
      Grafana dashboard.

## Course mapping

The DocuMind course by krishnaik06 (AIsystemdesign) builds the RAG service and its API; it has no MCP branch.
This doc extends the "API" and "multi-tenant" branches: the same retrieval, tenant isolation and guardrails,
exposed as a read-only MCP server for AI assistants.
