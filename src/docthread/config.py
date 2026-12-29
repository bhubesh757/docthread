"""Settings for every component, read from DOCTHREAD_* environment variables or a .env file.

Mock mode (the default) wires deterministic fakes for the LLM, embeddings and web search,
so the whole product runs and tests pass with no API keys and no network.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DOCTHREAD_", env_file=".env", extra="ignore", env_nested_delimiter="__"
    )

    # --- runtime
    env: Literal["dev", "test", "staging", "prod"] = "dev"
    mode: Literal["mock", "live"] = "mock"
    data_dir: str = "./.docthread"
    log_level: str = "INFO"
    log_json: bool = True
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://localhost:8000"]
    )

    # --- models
    llm_provider: Literal["fake", "openai", "anthropic", "ollama"] = "fake"
    llm_model: str = "gpt-4o-mini"
    llm_fallback_models: list[str] = Field(default_factory=list)
    llm_base_url: str | None = None
    llm_api_key: SecretStr | None = None
    llm_timeout_s: float = 30.0
    llm_max_retries: int = 2
    vision_enabled: bool = False
    embedding_provider: Literal["hash", "openai", "ollama", "sentence-transformers"] = "hash"
    embedding_model: str = "text-embedding-3-small"
    embedding_dim: int = 384
    embedding_batch_size: int = 64

    # --- storage
    vector_store: Literal["memory", "chroma", "qdrant", "pgvector"] = "memory"
    vector_url: str | None = None
    collection: str = "docthread"
    database_url: str = "sqlite:///./.docthread/docthread.db"
    redis_url: str | None = None
    session_store: Literal["sqlite", "redis", "memory"] = "sqlite"
    sql_route_db: str = "./data/sample/brightvale.db"

    # --- ingestion
    chunk_strategy: Literal["fixed", "recursive", "markdown", "semantic"] = "markdown"
    chunk_size: int = 400
    chunk_overlap: int = 60
    max_upload_mb: int = 25
    pii_policy: Literal["off", "redact", "reject"] = "redact"
    contextual_headers: bool = True
    keep_originals: bool = True
    register_tables: bool = True
    semantic_breakpoint_percentile: float = 25.0
    max_images_per_document: int = 20

    # --- retrieval
    top_k: int = 5
    candidate_k: int = 20
    rrf_k: int = 60
    vector_weight: float = 1.0
    bm25_weight: float = 1.0
    router_enabled: bool = True  # False: every question goes to document search, with no model call to route it
    reranker: Literal["none", "lexical", "llm", "cross-encoder"] = "lexical"
    query_transform: Literal["none", "rewrite", "multi-query", "hyde", "decompose"] = "rewrite"
    min_relevance: float = 0.15
    web_search_enabled: bool = False
    web_search_provider: Literal["auto", "tavily", "duckduckgo", "fake"] = "auto"
    parent_expansion: bool = False
    cross_encoder_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    crag_enabled: bool = True
    sql_allowed_tables: list[str] = Field(default_factory=lambda: ["customers", "outages", "bills"])
    session_ttl_s: int | None = None

    # --- generation
    answer_prompt: str = "answer@v2"
    context_token_budget: int = 3000
    history_token_budget: int = 1200

    # --- security
    auth_enabled: bool = True
    jwt_secret: SecretStr = SecretStr("change-me-in-prod-please-32-bytes-min")
    jwt_algorithm: str = "HS256"
    jwt_ttl_s: int = 900
    oidc_issuer: str | None = None
    oidc_audience: str | None = None
    oidc_jwks_url: str | None = None
    oidc_login_url: str | None = None  # IdP authorize URL the web app sends users to for SSO
    oidc_groups_claim: str = "groups"
    oidc_role_claim: str = "docthread_role"
    oidc_tenant_claim: str = "tid"
    oidc_default_role: str = "member"
    oidc_default_tenant: str = "default"
    oidc_auto_create_tenant: bool = False
    bootstrap_admin_key: SecretStr | None = None
    bootstrap_admin_email: str = "admin@docthread.local"
    guardrails_enabled: bool = True
    grounding_threshold: float = 0.35
    guard_backend: Literal["builtin", "nemo"] = "builtin"
    nemo_config_path: str | None = None
    guard_block_threshold: float = 0.6
    guard_screen_threshold: float = 0.5
    guard_retrieved_action: Literal["remove", "fence"] = "remove"
    guard_output_pii: Literal["redact", "off"] = "redact"
    guard_llm_classifier: bool = False
    max_question_chars: int = 4000
    toxicity_terms: list[str] | None = None
    toxicity_block: bool = False

    # --- performance
    cache_enabled: bool = True
    semantic_cache_threshold: float = 0.95
    cache_ttl_s: int = 3600
    semantic_cache_enabled: bool = True
    cache_max_entries: int = 2000
    router_cheap_model: str | None = None
    router_strong_model: str | None = None
    router_complexity_threshold: float = 0.5
    rate_limit_per_minute: int = 60
    tenant_daily_token_budget: int = 2_000_000
    tenant_daily_cost_usd: float = 50.0

    # --- observability
    otel_endpoint: str | None = None
    metrics_enabled: bool = True
    grafana_url: str | None = None

    # --- interfaces
    web_dist: str = "web/dist"
    mcp_http_enabled: bool = False

    # --- workers
    queue_backend: Literal["inline", "thread", "rq", "db"] = "thread"
    worker_threads: int = 2
    queue_name: str = "docthread-ingest"
    job_timeout_s: int = 1800
    job_max_retries: int = 3
    stale_after_days: int = 90

    @property
    def is_mock(self) -> bool:
        return self.mode == "mock"


@lru_cache
def get_settings() -> Settings:
    return Settings()
