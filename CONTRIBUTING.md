# Contributing to DocThread

## Set up

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]" -e ./sdk/python
pre-commit install            # ruff, mypy, gitleaks, yaml checks on every commit
cd web && npm install && cd ..
```

## Before you open a pull request

```bash
make lint typecheck test      # must be clean
make eval redteam             # quality and security gates (mock mode, offline)
make web-test                 # if you touched web/
make helm-lint                # if you touched deploy/helm
```

## Rules of the codebase

1. **Contracts first.** Module interfaces are in `docs/dev/CONTRACTS.md` and the REST contract in `docs/dev/API_CONTRACT.md`. Change them in the same pull request as the code, and update the SDK and web client when the REST contract changes.
2. **Tenant filter inside every search.** Never filter results after the search. Add a tenant isolation test for any new store or query path.
3. **One writer.** Only `ingestion/` writes the vector store and BM25. API handlers and agents read.
4. **No write tools for models.** Agent tools and MCP tools are read-only.
5. **Offline tests.** Unit and integration tests run in mock mode with no network. Mark tests that need real services with `@pytest.mark.live`.
6. **Metric names are a contract** with the Grafana dashboards. Add new metrics in `src/docthread/observability/metrics.py`; `tests/deploy/test_dashboards.py` checks every dashboard query.
7. **Prompts are versioned.** Add `answer@v3` next to `v2`; never edit a released version in place. Compare with `make eval`.
8. **Docs with code.** Each feature has a guide in `docs/`; update its "How it works" and "Configuration" sections.
9. **Made-up data only** in `data/`, tests and docs.

## Commit messages

Short imperative subject (under 72 characters), a blank line, then why the change is needed. Reference issues as `Fixes #123`.

## Reporting security issues

See [SECURITY.md](SECURITY.md). Do not open public issues for vulnerabilities.
