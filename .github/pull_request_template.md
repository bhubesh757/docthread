## What and why

<!-- One or two sentences: what changes and why. Link the issue: Closes #123 -->

## How it was tested

- [ ] `make test` passes (unit + integration, mock mode)
- [ ] `make lint typecheck` pass
- [ ] New or changed behaviour has tests

## AI changes (fill in if you touched prompts, models, retrieval, guardrails or the golden set)

- [ ] `make eval` passes the quality gate (paste the summary table below)
- [ ] `make redteam` passes
- [ ] Prompt changes add a new version (`name@vN`) instead of editing an old one
- [ ] Model or prompt change noted in the release notes

## Security and operations

- [ ] No secrets, keys or real customer data in code, tests, fixtures or logs
- [ ] Tenant filter still applied inside every search; only ingestion writes indexes
- [ ] New settings documented (`DOCTHREAD_*`) and added to Helm `values.yaml` if needed
- [ ] Dashboards/alerts updated if metric names changed (`make dashboards`)
