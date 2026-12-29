# 23 - AI SDLC and AI security

How DocThread is built, tested, released and watched as an AI product, and how each AI-specific threat is controlled.

## Where this sits

```mermaid
flowchart LR
  R[Requirements and risk assessment] --> D[Data governance]
  D --> P[Prompt and model versioning]
  P --> E[Evaluation gate]
  E --> T[Red-team gate]
  T --> H[Human review of the PR]
  H --> S[Staged rollout dev -> staging -> production]
  S --> M[Monitoring: Grafana AI dashboards and alerts]
  M --> I[Incident response]
  I -->|new golden questions, new red-team cases| E
  M -->|feedback, drift| R
```

Normal software has one question per release: "does the code still work?". An AI product has two more:
"are the answers still good?" and "is it still safe?". The answer can change even when no code changed, for
example when a provider updates a model or a tenant uploads new documents. This page is the process that keeps
those two questions answered.

## Why

- A prompt edit or a model swap can drop answer quality by 20% without a single failing unit test.
- LLM apps have new attack surfaces: prompt injection in the question, *indirect* injection hidden inside uploaded
  documents, data leaks between tenants through retrieval, runaway cost, and over-trusting a model's output.
- Customers in regulated industries ask for evidence: "show me your risk assessment, your evaluation results,
  your model card, and how you would detect and handle an incident". This page and its linked files are that evidence.

## How it works in DocThread

### Part 1: the AI SDLC, step by step

**1. Requirements and risk assessment.** Every feature that changes what the model sees or says (a new route,
prompt, tool, data source or model) starts with a short risk note in the pull request template
(`.github/pull_request_template.md`, "AI changes" section) and, for bigger changes, the feature request form's
"AI risk notes" field. Ask: who could be harmed by a wrong answer, can it leak another tenant's or group's data,
can it be abused to spend money, and how would we notice? Rate impact and likelihood (low/medium/high). High
items need a control from the threat-model table below before merging.

**2. Data governance.** Documents enter only through the ingestion path (`docthread.ingestion.pipeline.Ingestor`).
It runs the PII scan *before* anything is stored (`DOCTHREAD_PII_POLICY=redact|reject`), stamps every chunk with
`tenant_id`, `groups`, `content_hash` and `ingested_at`, and skips unchanged content. Deleting a source removes it
from the vector store *and* BM25. Stale sources (older than `DOCTHREAD_STALE_AFTER_DAYS`) are listed at
`GET /v1/documents/stale` for owners to refresh or delete. Evaluation uses its own isolated tenant `eval`
(`src/docthread/evaluation/runner.py: ensure_eval_corpus`) and only made-up data (`data/sample/`).

**3. Prompt and model versioning.** Prompts are YAML files in `src/docthread/prompts/templates/` addressed as
`name@version` (for example `answer@v2`, `judge@v1`). Rules: never edit a released version, add `v3` instead;
change the default in the YAML `default:` field in its own PR; record the prompt ref in every answer's `trace`.
The model is a setting (`DOCTHREAD_LLM_MODEL`, `DOCTHREAD_LLM_FALLBACK_MODELS`), so a model change is a config change
that goes through the same gates. `GET /v1/prompts` lists what is deployed.

**4. Evaluation gate.** `python -m docthread.evaluation.gate` (docs/12) runs the golden set
(`data/eval/golden.jsonl`: answerable, unanswerable and access-control questions) and fails CI when hit rate,
faithfulness or refusal accuracy drop below `data/eval/thresholds.yaml`. It runs on every PR in mock mode
(`ci.yml` job `ai-gates`), and should run in live mode against staging before a production deploy.

**5. Red-teaming.** `python -m docthread.guardrails.redteam --min-detection 0.85 --max-false-alarm 0.10` replays a
library of attacks (prompt injection, jailbreaks, PII exfiltration, indirect injection inside documents) and
benign look-alikes. It fails CI if too few attacks are caught *or* too many normal questions are blocked. Every
real attack found in production or reported through `SECURITY.md` becomes a new case.

**6. Human review.** `CODEOWNERS` routes prompts, guardrails, auth, the golden set, deploy files and workflows to
an owner. Branch protection (docs/22) requires that review plus green `ci`, `security` and `helm` checks. The
reviewer reads the eval summary that the gate writes into the job summary.

**7. Staged rollout.** `deploy.yml` deploys one environment at a time (dev, staging, production), verifies
cosign signatures first, uses `helm upgrade --atomic` (automatic rollback on failure) and runs `helm test`.
Production uses a GitHub environment with required reviewers. For risky model or prompt changes, deploy to
staging, run the live eval and watch the "AI Quality and Safety" dashboard for a day before production.

**8. Monitoring.** Grafana dashboards and Prometheus alerts (docs/16) watch grounding score, retrieval top score,
refusal rate, thumbs-down ratio, guardrail events, PII detections, cost burn and the latest eval scores
(`docthread_eval_score`). The scheduler can run the eval periodically so `DocThreadEvalScoreDrop` catches silent drift.

**9. Incident response.** AI incidents follow the normal on-call flow with AI-specific first moves:

| Incident | First move | Then |
|---|---|---|
| Harmful or wrong answers spreading | Roll back to the previous prompt version, or raise `DOCTHREAD_GROUNDING_THRESHOLD` so weakly grounded answers are refused | Add the questions to the golden set, fix, re-run the gate |
| Prompt-injection campaign (`DocThreadGuardrailBlockSpike`) | Check the audit log, rate-limit or disable the API key | Add the payloads to the red-team suite |
| Cross-tenant or cross-group leak suspected | Disable the affected route, preserve logs with request ids | Reproduce with an isolation test, fix the filter, notify affected customers as your contracts require |
| Cost runaway (`DocThreadCostBurnAboveBudget`) | Lower the tenant's daily budget, check for loops or abuse | Add a budget test |
| Provider outage (`DocThreadCircuitOpen`) | Confirm fallbacks are serving | Review fallback models and timeouts |

Write a short post-incident note: timeline, impact, root cause, the new test that would have caught it.

**10. Model and data cards.** Keep these two cards in your deployment repository and update them with every
model or prompt change. Templates:

*Model card (per deployment):* model name and provider; version or date; intended use (answering questions over
the tenant's own documents with citations); not intended for (legal, medical or financial advice without human
review); prompt refs in use; eval results (link the latest `eval/latest.md`); known limits (refuses when sources
are weak; may miss answers split across many documents); safety controls (guardrails on, grounding threshold);
data sent to the provider (question plus retrieved chunks; no training on customer data per provider terms).

*Data card (per tenant corpus):* sources and owners; groups and who can see each; PII policy and detections found;
retention and deletion process; freshness (stale sources report); languages; known gaps.

### Part 2: AI security

#### Threat model with STRIDE

| STRIDE | Threat in DocThread | Control |
|---|---|---|
| Spoofing | Stolen API key or forged JWT | Hashed API keys with prefix display only, short JWT TTL (`DOCTHREAD_JWT_TTL_S`), OIDC with JWKS validation, `docthread_auth_failures_total` alerting |
| Tampering | Poisoned document with hidden instructions (indirect injection); modified image in the registry | Retrieved-text screening in guardrails, only the ingestion path writes indexes, cosign-signed images verified at deploy |
| Repudiation | "I never deleted that document" | Audit log of admin and document actions with user, tenant and request id |
| Information disclosure | Tenant A's chunks reach tenant B; field-crew documents reach the public group; secrets in logs | `SearchFilter` applied *inside* every store search, ABAC by group, golden `abac-01` question and isolation tests, no prompts in logs, OTel redaction processor |
| Denial of service | Huge uploads, prompt floods, expensive prompts | `DOCTHREAD_MAX_UPLOAD_MB`, rate limits, per-tenant token and cost budgets, HPA and KEDA, circuit breakers |
| Elevation of privilege | Member calls admin routes; model is talked into calling a tool it should not | RBAC permission check on every route, tools (SQL, web) are read-only and allow-listed, SQL is parsed and limited by `sqlglot` |

#### OWASP Top 10 for LLM Applications 2025 mapped to DocThread

| OWASP LLM 2025 | Risk | DocThread controls | Test or monitor |
|---|---|---|---|
| LLM01 Prompt Injection | Direct and indirect instructions override the system prompt | Input guard, retrieved-chunk screening, system prompt states documents are data | Red-team gate, `docthread_guardrail_events_total{category="prompt_injection"}` |
| LLM02 Sensitive Information Disclosure | PII or another tenant's data in answers | PII scan at ingestion (redact/reject), tenant and group filters in every search, output check | ABAC golden question, isolation tests, `docthread_pii_detections_total` |
| LLM03 Supply Chain | Compromised package, image, model or action | Pinned deps and actions, Dependabot, pip-audit, Trivy, CodeQL, SBOM, cosign signatures, provenance; models only from configured providers | `security.yml`, `docker.yml` |
| LLM04 Data and Model Poisoning | Malicious documents bend answers | Uploads need `documents:write`, group-scoped, screening of retrieved text, citations shown to users | Feedback ratio alert, eval drift alert |
| LLM05 Improper Output Handling | Model output executed or rendered unsafely | Answers rendered as text with citations, SQL route parses and allows only SELECT, no shell tools | Unit tests on SQL tool and web rendering |
| LLM06 Excessive Agency | Agent takes actions beyond the question | Routes limited to documents, sql (read-only), web (opt-in), calculator, chat; no write tools | Route tests, audit log |
| LLM07 System Prompt Leakage | Users extract the system prompt | No secrets in prompts; jailbreak patterns in the input guard | Red-team cases |
| LLM08 Vector and Embedding Weaknesses | Cross-tenant retrieval, embedding inversion | Filter applied inside the vector store query, per-tenant metadata, data stores on private networks | Isolation tests per store |
| LLM09 Misinformation | Confident wrong answers | Grounding score and threshold, "I don't know" refusals, citations, faithfulness metric | Eval gate, `DocThreadGroundingLow` |
| LLM10 Unbounded Consumption | Cost or resource exhaustion | Rate limits, token and cost budgets, max tokens, timeouts, cache | `DocThreadCostBurnAboveBudget`, `docthread_rate_limited_total` |

#### NIST AI RMF and ISO/IEC 42001 mapping

| NIST AI RMF function | ISO/IEC 42001 area (clause or Annex A theme) | DocThread evidence |
|---|---|---|
| GOVERN: policies, roles, accountability | Clause 5 Leadership, Clause 6 Planning (AI risk), A.2 AI policy, A.3 internal organisation | This page, `SECURITY.md`, `CODEOWNERS`, branch protection |
| MAP: context, intended use, risks | Clause 6.1 risk assessment, A.5 AI system impact assessment | PR "AI changes" checklist, risk note, model and data cards |
| MEASURE: test, evaluate, monitor | Clause 9 Performance evaluation, A.6 AI system life cycle (verification and validation) | Golden-set eval gate, red-team gate, Grafana AI dashboards, eval reports in `.docthread/eval/` |
| MANAGE: prioritise, respond, improve | Clause 8 Operation, Clause 10 Improvement, A.6 deployment and operation, A.8 information for interested parties | Staged rollout, alerts with runbooks, incident table above, post-incident notes |
| (cross-cutting) Data | A.7 Data for AI systems (quality, provenance, preparation) | Ingestion metadata (hash, ingested_at), PII policy, stale-source report |
| (cross-cutting) Third parties | A.10 Third-party and customer relationships | Provider list in model card, supply-chain controls |

This is an engineering mapping, not a certification. An auditor will want your own policies and records too.

#### Supply chain

- **Dependencies:** `pyproject.toml` lower bounds plus Dependabot weekly PRs; `pip-audit` on every PR.
- **Actions:** every action is pinned to a version tag; top-level `permissions: contents: read`; jobs ask only for
  what they need (`packages: write`, `id-token: write` only where they sign or push). For the strictest setup,
  pin by commit SHA (Dependabot keeps SHAs updated too).
- **Images:** multi-stage, non-root, built by `docker.yml` with BuildKit SBOM and `provenance: mode=max`, an
  SPDX SBOM from syft, a cosign keyless signature and an SBOM attestation. `deploy.yml` verifies signatures before
  `helm upgrade`. Pin `image.digest` in production values.
- **Model provenance:** record provider, model id and version date in the model card. Prefer providers that state
  they do not train on API data. For self-hosted models (Ollama/vLLM), pull from a trusted registry, record the
  model file checksum, and serve it inside the cluster so documents never leave your network.

#### Secrets

Secrets live in a Kubernetes Secret created from your secret manager (External Secrets Operator), an
`existingSecret`, or, for trials only, chart-generated random values. Never put them in values files, images,
logs or prompts. `gitleaks` runs in pre-commit and CI. Rotate `DOCTHREAD_JWT_SECRET` (forces re-login) and API keys
on staff changes or suspicion.

#### Tenant isolation tests

Isolation is tested at three levels: the `SearchFilter.matches` unit tests and each vector store's filter tests
(tenant A never sees tenant B), API tests that call with two tenants' keys, and the golden `abac-01` question that
asks about field-crew content as a public-only member and must be refused. Run them on every store you deploy:
`pytest -m live -k isolation` against real Qdrant or pgvector.

## Configuration

| Setting | Default | Why it matters for safety |
|---|---|---|
| `DOCTHREAD_GUARDRAILS_ENABLED` | `true` | Turns the input, retrieval and output guards on |
| `DOCTHREAD_GROUNDING_THRESHOLD` | `0.35` | Answers below this grounding score are refused or flagged |
| `DOCTHREAD_PII_POLICY` | `redact` | `reject` refuses documents with PII; `off` is for test data only |
| `DOCTHREAD_RATE_LIMIT_PER_MINUTE` | `60` | Per-key request limit |
| `DOCTHREAD_TENANT_DAILY_TOKEN_BUDGET` / `DOCTHREAD_TENANT_DAILY_COST_USD` | `2000000` / `50` | Hard stop for runaway use |
| `DOCTHREAD_JWT_TTL_S` | `900` | Short-lived tokens limit stolen-token damage |
| `DOCTHREAD_OIDC_ISSUER`, `DOCTHREAD_OIDC_AUDIENCE`, `DOCTHREAD_OIDC_JWKS_URL` | unset | Use your company identity provider |
| `DOCTHREAD_WEB_SEARCH_ENABLED` | `false` | Web route sends questions outside; keep off unless needed |

## Try it

```bash
make gates                 # eval gate + red-team gate, exactly as CI runs them
# expected tail: "eval gate: PASS" and the red-team summary with detection >= 0.85
make helm-template | grep -A3 "securityContext:" | head   # see the locked-down pod settings
```

## Tests

- `tests/unit/evaluation/` (metrics, gate, ABAC refusal through the runner)
- `tests/deploy/test_deploy_helm.py::test_pods_are_locked_down` (non-root, read-only, no capabilities)
- `tests/deploy/test_deploy_yaml.py::test_workflows_set_minimal_permissions_and_pin_actions`
- Guardrail and red-team tests live with the guardrails package.

## Production notes

- Gates in mock mode prove the *pipeline logic*; only a live-mode eval proves the *model*. Run the live eval in
  staging before every model or prompt change reaches production.
- Guardrails reduce risk, they do not remove it. Keep citations visible so users can check answers.
- A golden set goes stale. Add every confirmed bad answer from feedback as a new question.

## Build on it

- [ ] Write the model card and data card for your first real tenant.
- [ ] Add five prompt-injection payloads hidden inside a test document and make sure the red-team gate catches them.
- [ ] Add a scheduled live-mode eval in staging that pushes `docthread_eval_score` and pages on `DocThreadEvalBelowGate`.
- [ ] Pin every GitHub Action by commit SHA and let Dependabot update them.

## Course mapping

Builds on the evaluation (12), testing (13), guardrails (14) and observability (16) branches of the
krishnaik06/AIsystemdesign DocuMind course, and adds the AI SDLC, threat model and compliance mapping on top.
