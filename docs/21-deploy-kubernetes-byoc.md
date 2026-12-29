# 21 - Deploy on your own Kubernetes cluster (BYOC)

Install DocThread with one Helm chart on any CNCF Kubernetes: EKS, AKS, GKE, OpenShift, k3s or a laptop cluster.

## Where this sits

```mermaid
flowchart TB
  U[Users / SDK / MCP clients] --> ING[Ingress + TLS by cert-manager]
  subgraph ns[namespace: docthread]
    ING --> WEB[web: nginx :8080]
    ING -->|/v1| API[api: FastAPI :8000, HPA]
    WEB --> API
    API --> Q[(Redis queue)]
    Q --> WK[worker: ingestion, KEDA]
    SCH[scheduler: Deployment or CronJob] --> API
    MCP[mcp :8765]
  end
  API --> PG[(Postgres: users, sessions, jobs)]
  API --> VDB[(Qdrant or pgvector)]
  WK --> VDB
  API -->|HTTPS 443 only| LLM[LLM provider or in-cluster Ollama/vLLM]
  PROM[Prometheus] -->|ServiceMonitor| API
  ESO[External Secrets] --> SEC[Secret] --> API
```

## Why

Enterprises want their documents to stay in *their* cloud account, under *their* network rules and audit.
"Bring your own cluster" means you run DocThread next to your data with the same chart we test in CI. The chart only
uses standard Kubernetes objects, plus optional ones (cert-manager, Prometheus Operator, KEDA, External Secrets)
that it turns on only when you ask.

## How it works in DocThread

The chart lives in `deploy/helm/docthread/`. Key files: `values.yaml` (every option with comments),
`values.schema.json` (Helm rejects typos and wrong types), `templates/deployments.yaml` (one Deployment per
component), `templates/networkpolicy.yaml`, `templates/monitoring.yaml`, `values-dev.yaml`, `values-production.yaml`.

### Step 0. Words you will meet

- **Cluster**: machines that run containers. **Namespace**: a folder inside the cluster; DocThread goes in `docthread`.
- **Pod**: one running copy of a container. **Deployment**: keeps N pods running and replaces them on upgrade.
- **Service**: a stable name for a set of pods (`docthread-api:8000`). **Ingress**: the front door from the internet.
- **Secret / ConfigMap**: settings given to pods as environment variables (Secret for passwords and keys).
- **Helm chart**: a package of these objects with settings (values). **Release**: one installed copy of a chart.

### Step 1. Prerequisites

| Tool | Check | Notes |
|---|---|---|
| kubectl 1.28+ | `kubectl version --client` | Talks to the cluster |
| helm 3.14+ | `helm version` | Installs the chart |
| A cluster | `kubectl get nodes` shows `Ready` nodes | 2 vCPU / 4 GB free is enough for a trial |
| An ingress controller | `kubectl get ingressclass` | ingress-nginx, Traefik, AWS ALB, AKS App Routing, GKE, OpenShift routes |
| cert-manager (optional) | `kubectl get clusterissuer` | Free TLS from Let's Encrypt |
| kube-prometheus-stack (optional) | `kubectl get crd servicemonitors.monitoring.coreos.com` | Metrics, alerts, dashboards |

### Step 2. Try it locally first (kind or k3d)

```bash
kind create cluster --name docthread                      # or: k3d cluster create docthread -p "8080:80@loadbalancer"
make docker TAG=dev                                   # builds docthread-api, docthread-worker, docthread-web
kind load docker-image docthread-api:dev docthread-worker:dev docthread-web:dev --name docthread
helm upgrade --install docthread deploy/helm/docthread -n docthread --create-namespace -f deploy/helm/docthread/values-dev.yaml
kubectl -n docthread get pods -w                          # wait until all are Running and READY 1/1
helm test docthread -n docthread                              # expect: Phase: Succeeded
kubectl -n docthread port-forward svc/docthread-web 8080:8080 # open http://localhost:8080/app/
```

`values-dev.yaml` runs mock mode (no API keys) with the bundled Postgres, Redis and Qdrant.

### Step 3. Create the namespace and secrets (real cluster)

```bash
kubectl create namespace docthread
kubectl -n docthread create secret generic docthread-secrets \
  --from-literal=DOCTHREAD_JWT_SECRET="$(openssl rand -base64 48)" \
  --from-literal=DOCTHREAD_BOOTSTRAP_ADMIN_KEY="sk_live_$(openssl rand -hex 24)" \
  --from-literal=DOCTHREAD_LLM_API_KEY="<your provider key>" \
  --from-literal=DOCTHREAD_DATABASE_URL="postgresql://docthread:<password>@<host>:5432/docthread" \
  --from-literal=DOCTHREAD_REDIS_URL="rediss://:<password>@<host>:6380/0" \
  --from-literal=DOCTHREAD_VECTOR_URL="https://<qdrant-host>:6333"
```

Then set `secrets.existingSecret: docthread-secrets`. Better for production: External Secrets Operator syncs from
AWS Secrets Manager, Azure Key Vault, GCP Secret Manager or Vault (`externalSecrets.enabled: true`, see
`values-production.yaml`). Never put secret values into a values file that is committed.

### Step 4. Write your values file

Start from `values-production.yaml` and change:

| What | Key | Example |
|---|---|---|
| Image version | `image.tag` (or `image.digest`) | `1.0.0` |
| Mode and model | `config.DOCTHREAD_MODE`, `config.DOCTHREAD_LLM_PROVIDER`, `config.DOCTHREAD_LLM_MODEL` | `live`, `openai`, `gpt-4o-mini` |
| Vector store | `config.DOCTHREAD_VECTOR_STORE` | `qdrant` or `pgvector` |
| Queue | `config.DOCTHREAD_QUEUE_BACKEND` | `rq` (needs Redis) |
| Host name | `ingress.hosts` | `[docthread.yourcompany.com]` |
| Ingress class | `ingress.className` | see the table below |
| Private data stores | `networkPolicy.dataStoreCIDRs` | `[10.20.0.0/16]` |

**Per cloud:**

| Platform | Ingress | TLS | Identity for cloud APIs | Storage class | Notes |
|---|---|---|---|---|---|
| EKS | `className: alb` with `alb.ingress.kubernetes.io/scheme: internet-facing`, `target-type: ip` | ACM certificate annotation or cert-manager | IRSA: `serviceAccount.annotations.eks.amazonaws.com/role-arn` | `gp3` | Managed: RDS Postgres (pgvector extension), ElastiCache Redis |
| AKS | `className: webapprouting.kubernetes.azure.com` or `nginx` | cert-manager or Key Vault | Workload Identity: `azure.workload.identity/client-id` | `managed-csi` | Azure Database for PostgreSQL, Azure Cache for Redis |
| GKE | `className: gce` (or `gce-internal`) | Google-managed certificates or cert-manager | Workload Identity: `iam.gke.io/gcp-service-account` | `standard-rwo` | Cloud SQL (pgvector), Memorystore |
| OpenShift | `className: openshift-default` | Router certificates | | cluster default | Set `openshift: true` so the restricted SCC assigns user ids |
| On-prem / k3s | `nginx` or `traefik` | cert-manager with your CA | | `local-path` / Longhorn | Bundled stores are fine for small teams; back them up |

For the NetworkPolicy, set `networkPolicy.ingressControllerNamespaceLabels` to your ingress controller's
namespace (for example `kubernetes.io/metadata.name: ingress-nginx`). Policies only work if your CNI enforces
them (Calico, Cilium, AKS/GKE/EKS network policy add-ons).

### Step 5. Ingress and TLS

```yaml
ingress:
  enabled: true
  className: nginx
  hosts: [docthread.yourcompany.com]
  tls: {enabled: true}
  certManager: {enabled: true, clusterIssuer: letsencrypt-prod}
```

The chart routes `/v1`, `/healthz`, `/readyz` to the api and `/` to the web app; `/metrics` is never public. For
streaming answers keep proxy buffering off and the read timeout above 60 s (see the annotations in
`values-production.yaml`).

### Step 6. External Postgres, Redis and vector DB

Recommended for production: managed services, private networking, encryption at rest, automated backups. Put
their URLs in the Secret (`DOCTHREAD_DATABASE_URL`, `DOCTHREAD_REDIS_URL`, `DOCTHREAD_VECTOR_URL`). For pgvector, run
`CREATE EXTENSION IF NOT EXISTS vector;` once. The bundled StatefulSets (`postgresql.enabled`, `redis.enabled`,
`qdrant.enabled`) are single-replica and meant for trials.

### Step 7. Single sign-on (OIDC)

Create an OIDC client in your identity provider (Keycloak, Entra ID, Okta, Auth0, Google), add a `groups` claim
and a `tenant_id` claim, then set `config.DOCTHREAD_OIDC_ISSUER`, `DOCTHREAD_OIDC_AUDIENCE` and `DOCTHREAD_OIDC_JWKS_URL`.
`deploy/compose/keycloak/docthread-realm.json` is a made-up example realm showing the mappers.

### Step 8. Install

```bash
helm upgrade --install docthread oci://ghcr.io/bhubesh757/charts/docthread --version 1.0.0 \
  -n docthread -f my-values.yaml --atomic --wait --timeout 10m
helm test docthread -n docthread
```

`--atomic` rolls back automatically if pods do not become ready. Read the printed NOTES for next steps.

### Step 9. Upgrades and rollbacks

```bash
helm diff upgrade docthread oci://ghcr.io/bhubesh757/charts/docthread --version 1.1.0 -n docthread -f my-values.yaml  # helm-diff plugin
helm upgrade docthread oci://ghcr.io/bhubesh757/charts/docthread --version 1.1.0 -n docthread -f my-values.yaml --atomic
helm history docthread -n docthread
helm rollback docthread 3 -n docthread        # back to revision 3
```

Rolling updates keep `maxUnavailable: 0` and PodDisruptionBudgets keep at least one api and web pod during node
drains. Database tables are created by each module with `CREATE TABLE IF NOT EXISTS`, so upgrades need no manual
migration step; take a database snapshot before major versions anyway.

### Step 10. Scaling

- api and web: HPA on CPU (`api.autoscaling`), 2-10 replicas by default. The api is stateless.
- workers: `worker.keda.enabled=true` scales on Redis queue length, down to zero when idle (install KEDA first;
  with external Redis, give the worker a `REDIS_ADDRESS` env through `extraEnv` or use a KEDA
  `TriggerAuthentication` in `worker.keda.authenticationRef`).
- scheduler: exactly one (`Recreate` strategy) or `scheduler.mode=cronjob`.
- Pods are spread across zones and nodes (`topologySpread.enabled`).

### Step 11. Backups

- Postgres: managed snapshots or `pg_dump` CronJob; this holds users, keys (hashed), sessions, jobs, audit.
- Vector DB: Qdrant snapshots API or the managed service's backups. You can also rebuild indexes from the source
  documents with `POST /v1/documents/reindex`.
- Redis: queue only; losing it loses queued jobs, which can be resubmitted.
- Store backups in another account or region and test a restore every quarter.

## Configuration

| Value | Default | Meaning |
|---|---|---|
| `image.repository` / `tag` / `digest` | `ghcr.io/bhubesh757/docthread-api` / appVersion / empty | Python image |
| `config.*` | mock mode, memory store | Any `DOCTHREAD_*` setting (ConfigMap) |
| `secrets.existingSecret` | empty | Use your own Secret |
| `externalSecrets.enabled` | `false` | Sync secrets with External Secrets Operator |
| `api/worker/scheduler/web/mcp.enabled` | `true` | Turn components on or off |
| `ingress.*` | disabled | Host, class, TLS, cert-manager |
| `networkPolicy.enabled` | `true` | Default-deny plus explicit allows |
| `monitoring.*` | enabled when CRDs exist | ServiceMonitor, PrometheusRule, dashboards |
| `postgresql/redis/qdrant.enabled` | `false` | Bundled trial data stores |
| `openshift` | `false` | Drop fixed UIDs for OpenShift SCCs |

## Try it

```bash
make helm-lint                                   # expect: 1 chart(s) linted, 0 chart(s) failed (three times)
helm template docthread deploy/helm/docthread -n docthread | kubeconform -strict -ignore-missing-schemas -summary
# expect: Summary: 19 resources found ... Invalid: 0, Errors: 0
```

Optional Kustomize users: `deploy/k8s/kustomize/` inflates the same chart with overlays.

## Tests

`python3 -m pytest tests/deploy/test_deploy_helm.py -q` renders the chart with default, dev, production, OpenShift and
"everything on" values, checks that every pod is non-root with a read-only root filesystem and no capabilities,
that `/metrics` is not routed, that `existingSecret` replaces the chart Secret and that the schema rejects bad
values. CI's `helm.yml` also validates against Kubernetes 1.28 and 1.31 schemas and installs the chart on kind.

## Production notes

- Failure modes: pods stuck `Pending` (not enough CPU/memory or no storage class), `CrashLoopBackOff` (bad
  settings: `kubectl logs`), `ImagePullBackOff` (registry access: `imagePullSecrets`), ingress 404 (wrong
  `className` or host), readiness failing (database or vector DB unreachable: check NetworkPolicy CIDRs).
- Egress: `networkPolicy.llmEgress` allows HTTPS to the internet except private ranges and the cloud metadata IP.
  Tighten it to your LLM gateway's CIDR when you have one, or run Ollama/vLLM inside the cluster.
- Run `DOCTHREAD_ENV=prod` with real secrets; the chart generates random JWT/bootstrap keys once if you leave them
  empty, and keeps them across upgrades.

## Build on it

- [ ] Install on kind with `values-dev.yaml` and run `helm test`.
- [ ] Switch the dev install to `scheduler.mode=cronjob` and watch `kubectl get cronjobs,jobs`.
- [ ] Install KEDA and enable `worker.keda`; upload 50 documents and watch workers scale.
- [ ] Write a values file for your cloud with an External Secrets store and private data-store CIDRs.

## Course mapping

Goes beyond the krishnaik06/AIsystemdesign DocuMind course: it packages the course's API, workers and
multi-tenant design (branches 6, 11 and 17) for production Kubernetes.
