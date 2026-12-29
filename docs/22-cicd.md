# 22 - CI/CD pipelines

What runs on every pull request, on main, on a version tag and on a manual deploy, and how to set it up.

## Where this sits

```mermaid
flowchart LR
  PR[pull request] --> CI[ci.yml: lint, types, tests, SDK, web, AI gates]
  PR --> SEC[security.yml: pip-audit, bandit, gitleaks, Trivy, CodeQL]
  PR --> HELM[helm.yml: lint, kubeconform, install on kind]
  PR --> DOCKB[docker.yml: build only]
  MAIN[merge to main] --> DOCKP[docker.yml: push to GHCR, SBOM, cosign sign]
  TAG[tag v1.2.3] --> REL[release.yml: wheels, Helm chart to GHCR, GitHub release]
  TAG --> DOCKP
  MANUAL[Run workflow] --> DEP[deploy.yml: verify signatures, helm upgrade --atomic, helm test]
  DEP --> ENV{GitHub environment: dev / staging / production with reviewers}
```

## Why

Every change should be checked the same way, by a machine, before a person spends time reviewing it, and every
release should be built from the repository, signed, and deployable with one button that can be undone.

## How it works in DocThread

All workflows are in `.github/workflows/`. Each starts with `permissions: contents: read`; jobs that push or
sign add only what they need. Actions are pinned to version tags and kept fresh by Dependabot.

1. **`ci.yml`** (every PR and push to main)
   - `lint`: `ruff check .` and `mypy src`.
   - `test`: pytest on Python 3.11, 3.12 and 3.13 with coverage (`coverage.xml` artifact).
   - `sdk`: installs `sdk/python` and runs its tests.
   - `web`: Node 22, `npm ci`, lint, `npm run build`, `npm test` in `web/`.
   - `ai-gates`: the red-team gate and the evaluation gate in mock mode; the eval summary appears in the job
     summary and the report is kept as an artifact for 30 days.
2. **`security.yml`** (every PR, main, and weekly on Monday): `pip-audit` (known CVEs), `bandit` (Python
   security lint), `gitleaks` (committed secrets), Trivy filesystem + IaC scan (Dockerfile, Helm, YAML) and image
   scan (fails on fixable HIGH/CRITICAL), CodeQL for Python and JavaScript/TypeScript, OpenSSF Scorecard on main.
   Findings land in the repository's Security tab.
3. **`docker.yml`** (PRs build only; main and `v*` tags push): Buildx builds `docthread-api`, `docthread-worker` and
   `docthread-web` for amd64 and arm64, pushes to `ghcr.io/<owner>/`, creates an SBOM and SLSA provenance, an SPDX
   SBOM with syft, signs each image with cosign keyless (GitHub OIDC, no keys to manage) and attests the SBOM.
4. **`helm.yml`** (PRs touching deploy/): regenerates dashboards and fails if the chart copies drifted, runs
   `helm lint --strict` with all example values, renders against Kubernetes 1.28 and 1.31 schemas with
   kubeconform (CRDs from the community catalog), then `ct lint` and `ct install` on a kind cluster with images
   built in the job (`deploy/helm/docthread/ci/kind-values.yaml`), which also runs `helm test`.
5. **`release.yml`** (tag `v*`): builds the `docthread` wheel and the SDK wheel, packages the chart with the tag's
   version, pushes it to `oci://ghcr.io/<owner>/charts`, signs the chart file, writes `SHA256SUMS` and publishes a
   GitHub release with generated notes.
6. **`deploy.yml`** (manual): pick `dev`, `staging` or `production`, a version (or `local` for the chart in the
   commit) and optionally a dry run. It verifies image signatures, runs `helm upgrade --install --atomic --wait`,
   runs `helm test` and prints the release history. The job uses a GitHub *environment*, so production can require
   approval.
7. **Repository hygiene**: `dependabot.yml` (pip, npm, docker, actions, weekly, grouped), `CODEOWNERS`,
   `pull_request_template.md` (with the AI change checklist), issue forms for bugs and features, and
   `.pre-commit-config.yaml` locally (ruff, mypy, gitleaks, YAML/JSON checks, end-of-file).

### What runs when

| Event | ci | security | docker | helm | release | deploy |
|---|---|---|---|---|---|---|
| Pull request | yes | yes | build only | if deploy/ changed | | |
| Push to main | yes | yes (+ Scorecard) | push + sign | if chart changed | | |
| Tag `v1.2.3` | | | push + sign `1.2.3`, `1.2` | | yes | |
| Weekly | | yes | | | | |
| Manual | yes | yes | yes | yes | | yes |

## Configuration

**Secrets and variables** (Settings -> Secrets and variables -> Actions, or per environment):

| Name | Where | Used by | How to make it |
|---|---|---|---|
| `GITHUB_TOKEN` | automatic | docker, release, gitleaks | nothing to do; allow "Read and write" packages in Settings -> Actions |
| `KUBECONFIG_B64` | each environment | deploy | `base64 -w0 deploy-kubeconfig.yaml` for a ServiceAccount limited to the namespace |
| `NAMESPACE` (variable) | each environment | deploy | default `docthread` |
| `HOSTNAME` (variable) | each environment | deploy | your ingress host |

Make the deploy kubeconfig least-privilege: a ServiceAccount with a Role in the `docthread` namespace only, and a
short-lived token. On EKS/AKS/GKE you can replace it with OIDC federation (aws-actions/configure-aws-credentials,
azure/login, google-github-actions/auth) and a cloud role.

**Environments** (Settings -> Environments): create `dev`, `staging`, `production`. For `production` add
required reviewers, a wait timer if you like, and "deployment branches and tags: selected" (main and `v*`).

**Branch protection for main** (Settings -> Branches or Rulesets): require a pull request with 1 approval and
code-owner review; require status checks `lint and type-check`, `tests (python 3.12)`, `AI quality and safety
gates`, `web app (node 22)`, `secret scan`, `codeql (python)`; require branches up to date; block force pushes;
require signed commits if your team uses them.

## Try it

```bash
make lint typecheck test gates             # what ci.yml runs, locally
make helm-lint                             # what helm.yml runs first
actionlint                                 # lint the workflow files (https://github.com/rhysd/actionlint)
git tag v1.0.0 && git push origin v1.0.0   # starts release.yml and docker.yml
```

Then Actions -> deploy -> Run workflow -> environment `staging`, version `1.0.0`. Expected: a green run whose
last step shows `helm history` with the new revision `deployed`.

## Tests

`tests/deploy/test_deploy_yaml.py` parses every workflow, checks read-only top-level permissions, that every
action is pinned (no `@main`), that CI runs both AI gates with the documented thresholds, that deploy uses
environments and `--atomic`, and that Dependabot covers pip, npm, docker and actions. The workflows also pass
`actionlint` (with shellcheck).

## Production notes

- Forks: workflows from forked PRs get a read-only token and no secrets, so `docker.yml` only builds there.
- If `trivy-image` fails on a base-image CVE with no fix, it is ignored (`ignore-unfixed`); rebuild when Debian ships the fix (Dependabot bumps the base image).
- The eval gate in CI runs in mock mode. For model changes, run the gate in live mode against staging before
  approving the production deploy.
- Keep `deploy.yml`'s `concurrency` so two deploys to one environment never overlap.

## Build on it

- [ ] Turn on branch protection with the checks listed above and open a test PR.
- [ ] Add a `staging` environment and deploy `local` with `dry_run: true`.
- [ ] Replace `KUBECONFIG_B64` with cloud OIDC federation for your provider.
- [ ] Pin all actions by commit SHA and let Dependabot maintain them.

## Course mapping

Goes beyond the krishnaik06/AIsystemdesign DocuMind course: it adds the CI/CD, supply-chain and release process
around the course's testing and evaluation branches (12 and 13).
