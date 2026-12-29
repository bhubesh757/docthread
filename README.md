# DocThread

**Enterprise retrieval-augmented generation (RAG): cited, streamed answers from your own documents, with multi-tenant security, agentic routing, guardrails, evaluation gates and AI monitoring. Deploys to any Kubernetes cluster.**

*DocThread*: every answer is threaded back to the document passages it came from.

![DocThread end-to-end architecture](docs/images/00-end-to-end-architecture.png)

| | |
|---|---|
| **Use it from** | Web app (React), Python SDK, REST API (OpenAPI), MCP server (Claude Desktop, IDEs), `docthread` CLI |
| **Answers** | Hybrid search (vectors + BM25, weighted RRF), query rewriting, reranking, corrective RAG, cited and streamed answers, "I don't know" when the evidence is weak |
| **Agentic** | LangGraph router: documents, read-only text-to-SQL, web search, calculator, ReAct tool agent |
| **Data** | md, txt, pdf (tables + images), html, docx, csv, xlsx, json; PII scan before indexing; incremental and blue-green re-indexing; background workers |
| **Security** | OIDC single sign-on, JWT, hashed API keys, RBAC + ABAC (tenant and group filter inside every search), audit log, prompt-injection and data-leak guardrails, red-team gate in CI |
| **Operations** | Prometheus metrics, Grafana AI dashboards (latency, tokens, cost, quality, guardrail hits), OpenTelemetry traces, JSON logs, SLO alerts, budgets and rate limits |
| **Ship** | Docker, Compose full stack, Helm chart for bring-your-own-cluster (EKS, AKS, GKE, OpenShift, k3s), GitHub Actions CI/CD with SBOM and signed images |
| **Runs offline** | Mock mode (the default) uses deterministic fakes for the model, embeddings and web search, so everything runs and all tests pass with no API keys |

## Quick start (5 minutes, no API keys)

```bash
git clone https://github.com/bhubesh757/docthread.git && cd docthread
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

docthread doctor                 # checks config: mode mock, sqlite, memory vector store, fake LLM
docthread seed-demo              # builds the made-up SQL tables, creates tenant "default",
                             # prints an owner API key ONCE, and ingests data/sample/docs
docthread ask "When is a late fee charged?"
docthread serve                  # API on http://localhost:8000 (OpenAPI docs at /docs)
```

Then open the web app: either `cd web && npm install && npm run dev` (http://localhost:5173) or `npm run build` and open http://localhost:8000/app. Sign in with the API key that `seed-demo` printed.

The same in Python:

```python
from docthread_sdk import Client          # pip install ./sdk/python

client = Client("http://localhost:8000", api_key="sk_live_...")
answer = client.chat.ask("How long do customers have to dispute a bill?")
print(answer.answer)
for c in answer.citations:
    print(" -", c.label)
```

Switch to real models by setting `DOCTHREAD_MODE=live` plus a provider, for example:

```bash
export DOCTHREAD_MODE=live DOCTHREAD_LLM_PROVIDER=openai DOCTHREAD_LLM_MODEL=gpt-4o-mini \
       DOCTHREAD_EMBEDDING_PROVIDER=openai DOCTHREAD_EMBEDDING_MODEL=text-embedding-3-small \
       DOCTHREAD_EMBEDDING_DIM=1536 DOCTHREAD_LLM_API_KEY=...
# or a local model: DOCTHREAD_LLM_PROVIDER=ollama DOCTHREAD_LLM_MODEL=llama3.1:8b
```

## Full stack and Kubernetes

```bash
cp deploy/compose/.env.example deploy/compose/.env
docker compose -f deploy/compose/compose.yaml --profile full up -d --build
# web :8080  api :8000  mcp :8765  grafana :3000  prometheus :9090

helm upgrade --install docthread deploy/helm/docthread -n docthread --create-namespace \
  -f deploy/helm/docthread/values-production.yaml
```

Bring-your-own-cluster steps (secrets, ingress and TLS, external Postgres, Redis and vector DB, OIDC, upgrades) are in [docs/21](docs/21-deploy-kubernetes-byoc.md).

## Documentation

Start at **[docs/README.md](docs/README.md)**. It is a learning path: one guide per step, each with why, how it works in the code, configuration, commands to try with expected output, tests, production notes and exercises.

| Start here | |
|---|---|
| [Usage guide](docs/24-usage-guide.md) | Admin, tenant admin, member and developer journeys end to end |
| [Architecture](ARCHITECTURE.md) | Components, request and upload flows, data model, security model, scaling |
| [Codebase map](docs/images/01-codebase-map.png) | Where each package lives and how a question and an upload move through it |
| [REST API](docs/06-api.md) · [SDK](docs/19-python-sdk.md) · [MCP](docs/20-mcp-server.md) · [CLI](docs/reference/cli.md) | Interfaces |
| [Deploy to your cluster](docs/21-deploy-kubernetes-byoc.md) · [CI/CD](docs/22-cicd.md) · [Grafana AI monitoring](docs/16-observability-grafana.md) | Operations |
| [Guardrails and AI security](docs/14-guardrails-ai-security.md) · [AI SDLC](docs/23-ai-sdlc-and-ai-security.md) · [SECURITY.md](SECURITY.md) | Security |

## Repository layout

```text
src/docthread/          server: api, auth, agents (LangGraph), retrieval, generation, ingestion, guardrails,
                    performance, memory, evaluation, observability, workers, mcp_server, vectorstores
sdk/python/         docthread-sdk: sync + async client, streaming, typed models, LangChain retriever adapter
web/                React + TypeScript + Vite + Tailwind web app
deploy/             Dockerfiles, Compose, Helm chart, Kustomize, Grafana dashboards, Prometheus alerts, OTel
.github/workflows/  ci, security, docker, helm, release, deploy
data/               made-up sample documents ("Brightvale Energy"), golden evaluation set
security/           red-team attack set and threat model
tests/              unit (per package), integration (end to end), deploy (chart and dashboards)
docs/               step-by-step guides 00 to 24, contracts, reference
```

## Quality gates

```bash
make lint typecheck test       # ruff, mypy, pytest (731 tests, offline)
make eval                      # golden set: hit rate, recall@k, MRR, faithfulness, refusal accuracy
make redteam                   # prompt-injection and data-leak attack set, detection and false-alarm rates
make web-test                  # vitest + type check for the web app
make helm-lint                 # chart lint + kubeconform
```

CI runs all of these on every pull request and blocks the merge when quality or security drops.

## Status and honesty notes

Version 1.0.0. Everything above runs in mock mode and is covered by tests. Real providers (OpenAI, Anthropic, Ollama, Chroma, Qdrant, pgvector, Redis, OIDC providers, NeMo Guardrails) are implemented behind configuration but were tested with fakes or mocks, not against live services. Container images and the Helm install are validated by lint, schema checks and CI workflows, not yet by a live cluster run. See [CHANGELOG.md](CHANGELOG.md).

## Credits

The learning path follows the structure of the DocuMind RAG course in [krishnaik06/AIsystemdesign](https://github.com/krishnaik06/AIsystemdesign) (branches 01 to 17), extended with reliability, SDK, MCP, Kubernetes, AI security and CI/CD. The code here is an independent implementation. All sample data is invented.

## License

Apache License 2.0. See [LICENSE](LICENSE).
