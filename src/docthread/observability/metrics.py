"""Prometheus metrics. Names are a contract with the Grafana dashboards in deploy/grafana and docs/16."""

from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

REGISTRY = CollectorRegistry(auto_describe=True)
_LAT = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 16, 32)
_SCORE = (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)

HTTP_REQUESTS = Counter(
    "docthread_http_requests_total", "HTTP requests", ["method", "route", "status"], registry=REGISTRY
)
HTTP_LATENCY = Histogram(
    "docthread_http_request_duration_seconds", "HTTP latency", ["route"], buckets=_LAT, registry=REGISTRY
)
ASK_LATENCY = Histogram(
    "docthread_ask_duration_seconds", "End-to-end ask latency", ["route"], buckets=_LAT, registry=REGISTRY
)
STAGE_LATENCY = Histogram(
    "docthread_stage_duration_seconds", "Pipeline stage latency", ["stage"], buckets=_LAT, registry=REGISTRY
)
LLM_TOKENS = Counter("docthread_llm_tokens_total", "LLM tokens", ["model", "kind", "tenant"], registry=REGISTRY)
LLM_COST = Counter("docthread_llm_cost_usd_total", "LLM cost in USD", ["model", "tenant"], registry=REGISTRY)
LLM_REQUESTS = Counter("docthread_llm_requests_total", "LLM calls", ["model", "status"], registry=REGISTRY)
LLM_FALLBACKS = Counter(
    "docthread_llm_fallbacks_total", "Fallback to next model", ["from_model", "to_model"], registry=REGISTRY
)
CIRCUIT_STATE = Gauge("docthread_circuit_state", "0 closed, 1 half-open, 2 open", ["model"], registry=REGISTRY)
CACHE = Counter("docthread_cache_requests_total", "Answer cache lookups", ["result"], registry=REGISTRY)
GUARDRAIL = Counter(
    "docthread_guardrail_events_total", "Guardrail events", ["stage", "category", "action"], registry=REGISTRY
)
ANSWERS = Counter("docthread_answers_total", "Answers by outcome", ["route", "outcome"], registry=REGISTRY)
GROUNDING = Histogram(
    "docthread_grounding_score", "Grounding score of answers", buckets=_SCORE, registry=REGISTRY
)
TOP_SCORE = Histogram(
    "docthread_retrieval_top_score", "Top reranked score per question", buckets=_SCORE, registry=REGISTRY
)
RETRIEVED = Histogram(
    "docthread_retrieval_chunks",
    "Chunks passed to generation",
    buckets=(0, 1, 2, 3, 5, 8, 13, 21),
    registry=REGISTRY,
)
FEEDBACK = Counter("docthread_feedback_total", "User feedback", ["rating"], registry=REGISTRY)
INGEST_JOBS = Counter("docthread_ingest_jobs_total", "Ingestion jobs", ["status"], registry=REGISTRY)
INGEST_CHUNKS = Counter("docthread_ingest_chunks_total", "Chunks written", registry=REGISTRY)
PII_FOUND = Counter(
    "docthread_pii_detections_total", "PII found at ingestion", ["type", "action"], registry=REGISTRY
)
QUEUE_DEPTH = Gauge("docthread_queue_depth", "Jobs waiting", registry=REGISTRY)
QUEUE_AGE = Gauge("docthread_queue_oldest_job_age_seconds", "Age of oldest queued job", registry=REGISTRY)
RATE_LIMITED = Counter("docthread_rate_limited_total", "Requests refused by limits", ["kind"], registry=REGISTRY)
AUTH_FAILURES = Counter("docthread_auth_failures_total", "Failed authentications", ["reason"], registry=REGISTRY)
EVAL_SCORE = Gauge("docthread_eval_score", "Latest evaluation score", ["metric"], registry=REGISTRY)
DOCUMENTS = Gauge("docthread_documents", "Indexed sources", ["tenant"], registry=REGISTRY)


def record_usage(usage: object, tenant: str) -> None:
    model = getattr(usage, "model", "") or "unknown"
    LLM_TOKENS.labels(model, "prompt", tenant).inc(getattr(usage, "prompt_tokens", 0))
    LLM_TOKENS.labels(model, "completion", tenant).inc(getattr(usage, "completion_tokens", 0))
    LLM_COST.labels(model, tenant).inc(getattr(usage, "cost_usd", 0.0))
