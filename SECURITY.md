# Security policy

## Reporting a vulnerability

Please report security problems privately, never in a public issue or pull request.

1. Use GitHub's private reporting: **Security -> Advisories -> Report a vulnerability** on this repository.
2. Include: what you found, the affected version (`GET /v1/info`), steps to reproduce, and the impact you expect.
   Do not include real customer data or working credentials; made-up examples are enough.
3. You get an acknowledgement within 3 working days and a first assessment within 10 working days.
4. We agree a disclosure date with you. Fixes ship as a patch release with a GitHub Security Advisory, and
   you are credited unless you ask us not to.

Prompt-injection or jailbreak findings are welcome. Please send the exact input, the tenant settings
(`DOCTHREAD_GUARDRAILS_ENABLED`, prompt version) and the answer you got, so we can add it to the red-team suite.

## Supported versions

| Version | Supported |
|---|---|
| 1.x (latest minor) | Yes: security fixes and patch releases |
| 1.x (older minors) | Critical fixes only, for 6 months after the next minor ships |
| < 1.0 | No |

## Security features in DocThread

| Area | What DocThread does | Where |
|---|---|---|
| Authentication | DocThread JWTs, OIDC access tokens (Keycloak, Entra ID, Okta, Auth0...), hashed API keys shown once | `src/docthread/auth/`, docs/API_CONTRACT |
| Authorization | Roles `owner > admin > member > viewer` plus permission checks on every route | `src/docthread/auth/rbac.py` |
| Tenant isolation | Every vector, BM25 and SQL search is filtered by `tenant_id` and the caller's groups (ABAC) inside the store | `SearchFilter`, `src/docthread/vectorstores/` |
| Guardrails | Input checks (prompt injection, jailbreak, PII), screening of retrieved text (indirect injection), output grounding check | `src/docthread/guardrails/` |
| PII | Detected at ingestion before anything is stored; policy `redact` or `reject` | `DOCTHREAD_PII_POLICY` |
| Abuse and cost | Per-key rate limits, per-tenant daily token and cost budgets, circuit breakers on providers | `src/docthread/performance/` |
| Audit | Admin actions and auth failures are written to the audit log (`GET /v1/admin/audit`) | `src/docthread/api/` |
| AI quality gates | Golden-set evaluation and red-team gate block a release in CI when scores drop | `data/eval/`, `.github/workflows/ci.yml` |
| Supply chain | Pinned action versions, Dependabot, pip-audit, Trivy, CodeQL, gitleaks, SBOM (SPDX), cosign keyless signatures, SLSA provenance | `.github/workflows/` |
| Runtime | Non-root (uid 10001), read-only root filesystem, all Linux capabilities dropped, seccomp `RuntimeDefault`, default-deny NetworkPolicies | `Dockerfile`, `deploy/helm/docthread/` |
| Secrets | Never in images or values files: Kubernetes Secret, `existingSecret`, or External Secrets Operator | `deploy/helm/docthread/values.yaml` |
| Monitoring | Alerts for guardrail-block spikes, cost burn, grounding drops, open circuits and 5xx rate | `deploy/prometheus/rules/docthread-alerts.yaml` |

The full threat model (STRIDE, OWASP Top 10 for LLM Applications 2025, NIST AI RMF and ISO/IEC 42001 mapping)
is in [docs/23-ai-sdlc-and-ai-security.md](docs/23-ai-sdlc-and-ai-security.md).

## Hardening checklist for operators

- Set `DOCTHREAD_JWT_SECRET` and `DOCTHREAD_BOOTSTRAP_ADMIN_KEY` to long random values; rotate the bootstrap key after creating the first tenant.
- Run with `DOCTHREAD_ENV=prod`, behind TLS (cert-manager or your load balancer), with `networkPolicy.enabled=true`.
- Use managed Postgres/Redis/vector DB with encryption at rest and private networking; list their CIDRs in `networkPolicy.dataStoreCIDRs`.
- Verify image signatures before deploying (`cosign verify`, see `.github/workflows/docker.yml`) and pin images by digest.
- Keep `DOCTHREAD_GUARDRAILS_ENABLED=true` and `DOCTHREAD_PII_POLICY=redact` or `reject` unless you have a documented reason.
- Send logs to a store with access control; logs carry request ids and tenant ids, never prompts or document text by default.
