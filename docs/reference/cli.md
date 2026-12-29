# CLI reference: the `docthread` command

`docthread` (or `python -m docthread`) runs every DocThread process (API, workers, scheduler, MCP server) and lets an operator
ingest, ask, search, evaluate and create tenants and keys from a terminal. Code: `src/docthread/cli.py`
(`build_parser()`, one `cmd_*` function per command, `main(argv)`).

## Where this sits

```mermaid
flowchart LR
    OP[operator terminal / container CMD] --> CLI[docthread CLI]
    CLI -->|serve| API[uvicorn + create_app]
    CLI -->|worker / scheduler| WK[docthread.workers.worker / scheduler]
    CLI -->|mcp| MCP[docthread.mcp_server.server]
    CLI -->|ingest, ask, search, eval, seed-demo,<br/>create-tenant, create-key, doctor| C[(container c)]
```

## Why

- In Kubernetes every pod runs one command: `docthread serve`, `docthread worker`, `docthread scheduler`. One entry point
  keeps the Docker image and Helm chart simple.
- Some jobs belong on the server, not behind HTTP: creating the first tenant, seeding demo data, running the eval
  gate in CI, checking a broken deployment with `docthread doctor`.

## Who the CLI acts as

Data commands (`ingest`, `ask`, `search`, `seed-demo`) run as an internal owner of `--tenant` (default `default`),
audited as user `cli`. This is local operator access: anyone who can run the CLI on the server can already read the
database, so it adds no new power. Remote users always go through the API with their own key.
`ask` and `search` accept `--groups` to see what a user in those groups would see; without it, the owner role sees
every group.

## Commands

| Command | What it does | Example | Expected output |
|---|---|---|---|
| `serve [--host 127.0.0.1] [--port 8000] [--workers 1] [--reload]` | API + web app with uvicorn (`docthread.api.app:create_app`, factory mode) | `docthread serve --host 0.0.0.0` | JSON log lines, then `"message": "docthread api ready"` |
| `worker [--once] [--poll] [--interval 2]` | runs queued jobs (ingest, reindex); flags go to `docthread.workers.worker` | `docthread worker --once` | `ran N job(s)` |
| `scheduler [--once] [--interval 3600]` | periodic stale-document scan; flags go to `docthread.workers.scheduler` | `docthread scheduler --once` | one scan report in the log |
| `ingest PATH [--groups a,b] [--tenant T]` | ingest a file or a whole folder | `docthread ingest data/sample/docs` | JSON list of `IngestResult` |
| `ask "QUESTION" [--stream] [--session ID] [--groups] [--tenant]` | full pipeline answer | `docthread ask "How much is the late fee?" --stream` | streamed text, then `Sources:` and `- billing-policy.md` |
| `search "QUERY" [--top-k 5] [--groups] [--tenant]` | hybrid search, no generation | `docthread search "lone working" --groups field-crew` | JSON `{"results": [...], "queries": [...], "latency_ms": ...}` |
| `eval [--dataset golden] [--k 5] [--gate]` | runs `docthread.evaluation.runner.run_eval`; `--gate` compares with `data/eval/thresholds.yaml` | `docthread eval --gate` | summary JSON, then `GATE PASS` (exit 0) or `GATE FAIL` + reasons (exit 1) |
| `seed-demo [--docs data/sample/docs] [--tenant default] [--admin-email]` | builds the SQL demo db (`docthread.agents.sql_seed.seed`), creates the tenant if needed, ingests the sample docs (`field-crew-safety.md` into group `field-crew`) | `docthread seed-demo` | one line per file and `Seeded tenant 'default' with 5 chunks from data/sample/docs` |
| `create-tenant NAME --admin-email E [--id ID]` | new tenant + owner user + owner key | `docthread create-tenant "Northwind Grid" --admin-email it@northwind.example` | `{"tenant": {...}, "owner_api_key": "sk_live_...", "note": "The key is shown once..."}` |
| `create-key --name N [--role member] [--groups a,b] [--expires-in-days 90] [--tenant T]` | API key issued by the tenant's first owner | `docthread create-key --name claude-desktop --role member` | `{"id": "key_...", "key": "sk_live_...", ...}` |
| `mcp [--http] [--host 127.0.0.1] [--port 8765]` | MCP server, stdio (needs `DOCTHREAD_MCP_API_KEY`) or streamable HTTP (doc 20) | `docthread mcp --http` | logs go to stderr; stdout is the MCP protocol |
| `doctor` | checks config and connectivity, never prints secrets | `docthread doctor` | `[ok] database ...` lines and `All checks passed.` (exit 1 if any FAIL) |
| `version` / `--version` | prints the version | `docthread version` | `docthread 1.0.0` |

Exit codes: `0` success, `1` a command failed (a `DocThreadError` is printed as `error: <code>: <message>`, the eval
gate failed, or a doctor check failed), `2` bad arguments (argparse).

## Configuration

The CLI reads the same `DOCTHREAD_*` settings as the server (environment or `.env`), so point it at the same database
and vector store: `DOCTHREAD_DATABASE_URL`, `DOCTHREAD_VECTOR_STORE`, `DOCTHREAD_VECTOR_URL`, `DOCTHREAD_DATA_DIR`,
`DOCTHREAD_SQL_ROUTE_DB`. `serve` also reads `DOCTHREAD_HOST`/`DOCTHREAD_PORT` as defaults and `FORWARDED_ALLOW_IPS` for
proxy headers. `mcp` reads `DOCTHREAD_MCP_API_KEY`.

## Try it

```bash
cd /home/user/docthread
pip install -e '.[dev]'
docthread doctor
docthread seed-demo
docthread ask "What happens when a lone worker misses a check-in?" --groups field-crew --stream
docthread ask "What happens when a lone worker misses a check-in?" --groups public   # should not cite field-crew-safety.md
python -m docthread version
```

## Tests

`python3 -m pytest tests/unit/cli -q` (14 tests): every command is registered, `python -m docthread` works,
`ask`/`search` with stubs, worker flags passed through, `create-tenant` then `create-key` with the real `AuthService` (the new key
authenticates), `doctor`, the gate logic and exit code, `seed-demo` twice with the real ingestor (second run
reports `(unchanged)`), and that errors print instead of raising.

## Production notes

- Run `docthread doctor` as a Kubernetes init container or after each deploy; it exits 1 when the database or vector
  store is unreachable or the JWT secret is the default in staging/prod.
- Keys printed by `create-tenant` and `create-key` appear once. Pipe them straight into your secret manager rather
  than leaving them in shell history (`HISTCONTROL=ignorespace` and a leading space help).
- `seed-demo` is for demos and CI. Do not run it against a production tenant.
- `serve --reload` is for development only; in containers use `--workers` and one process per pod.

## Build on it

- [ ] Add `docthread export --tenant T` that writes every document's metadata to JSON (read-only, via
      `c.ingestor.list_documents`).
- [ ] Add `--json` to `doctor` so CI can parse the result.
- [ ] Add `docthread rotate-key KEY_ID` that creates a replacement key and revokes the old one.

## Course mapping

The DocuMind course by krishnaik06 (AIsystemdesign) runs each branch with its own scripts; DocThread folds them into
one CLI covering ingestion, querying, evaluation and the ingestion-workers branch.
