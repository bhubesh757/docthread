# DocThread developer commands. Run `make help` to list them.
# Everything works offline in mock mode unless you set DOCTHREAD_MODE=live.

PYTHON  ?= python3
PIP     ?= $(PYTHON) -m pip
COMPOSE ?= docker compose -f deploy/compose/compose.yaml
HELM    ?= helm
CHART   := deploy/helm/docthread
TAG     ?= dev
export DOCTHREAD_MODE ?= mock

.DEFAULT_GOAL := help
.PHONY: help install dev test test-unit test-integration lint format typecheck eval redteam gates web web-test \
        docker compose-up compose-mock compose-down compose-logs helm-lint helm-template dashboards seed run \
        precommit clean

help: ## List the targets
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

install: ## Install DocThread with every optional extra
	$(PIP) install -e ".[all]"

dev: ## Install for development (tests, linters, SDK, pre-commit hooks)
	$(PIP) install -e ".[dev]" pytest-cov pre-commit
	@if [ -f sdk/python/pyproject.toml ]; then $(PIP) install -e sdk/python; fi
	pre-commit install || true

test: ## Unit + integration tests (no network, no keys)
	$(PYTHON) -m pytest -m "not live"

test-unit: ## Unit tests only
	$(PYTHON) -m pytest tests/unit

test-integration: ## Integration tests only (app in-process)
	$(PYTHON) -m pytest -m integration

lint: ## ruff
	$(PYTHON) -m ruff check .

format: ## ruff auto-fix
	$(PYTHON) -m ruff check . --fix

typecheck: ## mypy on src
	$(PYTHON) -m mypy src

eval: ## Golden-set evaluation + quality gate (writes .docthread/eval/latest.md)
	$(PYTHON) -m docthread.evaluation.gate --min-hit-rate 0.8 --min-faithfulness 0.7 --min-refusal 0.8

redteam: ## Red-team gate for guardrails
	$(PYTHON) -m docthread.guardrails.redteam --min-detection 0.85 --max-false-alarm 0.10

gates: eval redteam ## Both AI gates, as in CI

web: ## Build the web app
	cd web && npm ci && npm run build

web-test: ## Web app tests
	cd web && npm test --if-present

docker: ## Build api, worker and web images (TAG=dev)
	docker build --target api -t docthread-api:$(TAG) .
	docker build --target worker -t docthread-worker:$(TAG) .
	docker build -t docthread-web:$(TAG) web

compose-up: ## Full local stack: api, worker, web, postgres, redis, qdrant, prometheus, grafana ...
	@test -f deploy/compose/.env || cp deploy/compose/.env.example deploy/compose/.env
	$(COMPOSE) --profile full up -d --build

compose-mock: ## Smallest stack: api + web in mock mode
	$(COMPOSE) --profile mock up -d --build

compose-down: ## Stop every compose profile (keeps volumes; add -v by hand to wipe data)
	$(COMPOSE) --profile full --profile mock --profile ollama --profile keycloak down

compose-logs: ## Follow api and worker logs
	$(COMPOSE) --profile full logs -f api worker

helm-lint: ## Lint the Helm chart with every example values file
	$(HELM) lint $(CHART) --strict
	$(HELM) lint $(CHART) --strict -f $(CHART)/values-dev.yaml
	$(HELM) lint $(CHART) --strict -f $(CHART)/values-production.yaml

helm-template: ## Render the chart to stdout (pipe into kubeconform)
	$(HELM) template docthread $(CHART) -n docthread --set monitoring.forceCRDs=true

dashboards: ## Regenerate Grafana dashboards and copy them + alerts into the chart
	$(PYTHON) deploy/grafana/build_dashboards.py

seed: ## Load the made-up Brightvale sample data
	docthread seed-demo

run: ## Run the API locally on http://localhost:8000 (mock mode)
	uvicorn --factory docthread.api.app:create_app --reload --port 8000

precommit: ## Run every pre-commit hook on all files
	pre-commit run --all-files

clean: ## Remove caches and build output
	rm -rf .pytest_cache .mypy_cache .ruff_cache build dist *.egg-info coverage.xml htmlcov
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
