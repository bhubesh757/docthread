# docthread-sdk

Python SDK for **DocThread**, the enterprise RAG platform. Typed sync and async clients for every endpoint in
`docs/dev/API_CONTRACT.md`, streaming answers over Server-Sent Events, automatic retries with backoff, and a
LangChain retriever.

## Install

```bash
pip install ./sdk/python                # from the DocThread repo root
pip install "./sdk/python[langchain]"   # with the LangChain adapter
```

## Quick start

```python
from docthread_sdk import Client

client = Client("http://localhost:8000", api_key="sk_live_...")  # or set DOCTHREAD_BASE_URL / DOCTHREAD_API_KEY
answer = client.chat.ask("When is a late fee charged?")
print(answer.answer)
for c in answer.citations:
    print(c.label, round(c.score, 2))
```

Streaming:

```python
for event in client.chat.stream("What happens in a SEV1 outage?"):
    if event.event == "token":
        print(event.text, end="")
```

Upload and wait for ingestion:

```python
result = client.documents.upload("data/sample/docs/billing-policy.md", groups=["public"])
print(result.chunks)
```

## Surface

| Area | Methods |
|---|---|
| top level | `info()`, `health(ready=False)`, `search(query, top_k=5, filters=None, transform=None)`, `prompts()` |
| `auth` | `token(api_key=None)`, `refresh()`, `me()` |
| `chat` | `ask(question, session_id=None, **options)`, `stream(question, session_id=None, raise_errors=False, **options)` |
| `documents` | `upload(path_or_bytes, filename=None, groups=None, metadata=None, wait=True)`, `list()`, `get(source, include_chunks=False)`, `delete(source)`, `reindex(sources=None, wait=False)`, `stale()` |
| `jobs` | `list()`, `get(job_id)`, `wait(job_id)` |
| `sessions` | `create(title=None)`, `list()`, `get(id)`, `delete(id)` |
| `feedback` | `send(request_id, "up" or "down", comment=None)` |
| `admin` | `stats()`, `audit()`, `users.*`, `groups.*`, `api_keys.*`, `tenants.*` |
| `eval` | `run(dataset="golden")`, `runs()` |

`AsyncClient` has the same surface with `await` / `async for`.

## Errors and retries

All errors derive from `DocThreadError`. API errors are `DocThreadAPIError` subclasses with `status_code`, `code`,
`message`, `details` and `request_id`: `AuthenticationError` (401), `PermissionDeniedError` (403),
`NotFoundError` (404), `ValidationError` (422), `GuardrailBlockedError`, `RateLimitError` (429, with
`retry_after`), `BudgetExceededError`, `ServerError` (5xx). Requests that fail with 429/502/503/504 or a
connection error are retried up to `max_retries` times (default 3) with exponential backoff, honouring
`Retry-After`.

Full guide: `docs/19-python-sdk.md`. License: Apache-2.0.
