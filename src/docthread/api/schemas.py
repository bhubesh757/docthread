"""Request and response models. They drive validation and the OpenAPI reference at /docs."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Open(BaseModel):
    """Response models for records owned by other layers: documented fields plus anything extra."""

    model_config = ConfigDict(extra="allow")


# ---- errors
class ErrorInfo(BaseModel):
    code: str = Field(examples=["rate_limited"])
    message: str = Field(examples=["Too many requests"])
    details: dict[str, Any] = Field(default_factory=dict)
    request_id: str = Field(examples=["req_3f9c2a7d1b8e4f60a2c1"])


class ErrorBody(BaseModel):
    error: ErrorInfo


ERRORS: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorBody, "description": "Missing or invalid credentials"},
    403: {"model": ErrorBody, "description": "Role lacks the permission"},
    422: {"model": ErrorBody, "description": "Validation failed"},
    429: {"model": ErrorBody, "description": "Rate limit or budget exceeded (see Retry-After)"},
}


# ---- auth
class TokenRequest(BaseModel):
    api_key: str = Field(min_length=8, examples=["sk_live_xxxxxxxxxxxxxxxxxxxx"])


class TokenResponse(BaseModel):
    access_token: str = Field(examples=["eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."])
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - a token type, not a secret
    expires_in: int = Field(examples=[900])


class MeResponse(BaseModel):
    user_id: str = Field(examples=["u_ops_lead"])
    tenant_id: str = Field(examples=["t_brightvale"])
    role: str = Field(examples=["admin"])
    groups: list[str] = Field(examples=[["public", "field-crew"]])
    auth_method: str = Field(examples=["api_key"])
    permissions: list[str] = Field(examples=[["documents:read", "chat:ask"]])


# ---- tenants, users, groups, keys
class TenantCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120, examples=["Brightvale Energy"])
    admin_email: str = Field(min_length=3, max_length=254, examples=["ops-admin@brightvale.example"])


class TenantCreated(Open):
    tenant: dict[str, Any]
    owner_api_key: str = Field(description="Shown once. Store it in a secret manager.")


class TenantOut(Open):
    id: str = Field(examples=["t_brightvale"])
    name: str = Field(examples=["Brightvale Energy"])
    created_at: str | None = None
    settings: dict[str, Any] = Field(default_factory=dict)


Role = Literal["owner", "admin", "member", "viewer"]


class UserCreate(BaseModel):
    email: str = Field(min_length=3, max_length=254, examples=["crew.lead@brightvale.example"])
    role: Role = "member"
    groups: list[str] = Field(default_factory=lambda: ["public"], examples=[["public", "field-crew"]])


class UserUpdate(BaseModel):
    role: Role | None = None
    groups: list[str] | None = None
    disabled: bool | None = None


class UserOut(Open):
    id: str = Field(examples=["u_9a1b2c3d"])
    email: str | None = None
    role: str | None = None
    groups: list[str] = Field(default_factory=list)


class GroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_\-]*$", examples=["field-crew"])
    description: str = Field(default="", max_length=500, examples=["Line crews and supervisors"])


class GroupOut(Open):
    name: str = Field(examples=["field-crew"])
    description: str | None = None


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80, examples=["ci-eval-bot"])
    role: Role | None = None
    groups: list[str] | None = None
    expires_in_days: int | None = Field(default=None, ge=1, le=3650, examples=[90])


class ApiKeyCreated(Open):
    id: str = Field(examples=["key_5d2e7f"])
    name: str = Field(examples=["ci-eval-bot"])
    prefix: str = Field(examples=["sk_live_ab12"])
    key: str = Field(description="Shown once.", examples=["sk_live_ab12cd34ef56gh78ij90"])


class ApiKeyOut(Open):
    id: str
    name: str | None = None
    prefix: str | None = None


# ---- documents and jobs
class IngestResultOut(Open):
    source: str = Field(examples=["billing-policy.md"])
    chunks: int = Field(examples=[6])
    skipped: bool = False
    pii_found: dict[str, int] = Field(default_factory=dict, examples=[{"email": 1}])
    pii_action: str | None = Field(default=None, examples=["redact"])
    file_type: str | None = Field(default=None, examples=["markdown"])
    content_hash: str | None = None
    warnings: list[str] = Field(default_factory=list)


class JobOut(Open):
    id: str = Field(examples=["job_7c1d9e"])
    kind: str = Field(examples=["ingest"])
    status: str = Field(examples=["queued"])
    attempts: int = 0
    result: Any = None
    error: str | None = None
    created_at: Any = None
    updated_at: Any = None


class JobAccepted(BaseModel):
    job_id: str = Field(examples=["job_7c1d9e"])
    source: str = Field(examples=["billing-policy.md"])
    status: str = Field(examples=["queued"])


class SourceOut(Open):
    source: str = Field(examples=["billing-policy.md"])
    chunks: int = Field(examples=[6])
    groups: list[str] = Field(default_factory=list, examples=[["public"]])
    file_type: str | None = None
    content_hash: str | None = None
    ingested_at: Any = None


class ReindexRequest(BaseModel):
    sources: list[str] | None = Field(default=None, examples=[["billing-policy.md"]])


# ---- search and chat
class SearchFilters(BaseModel):
    sources: list[str] | None = None
    file_types: list[str] | None = None
    page_min: int | None = Field(default=None, ge=0)
    page_max: int | None = Field(default=None, ge=0)


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=4000, examples=["How long do I have to pay a bill?"])
    top_k: int | None = Field(default=None, ge=1, le=50, examples=[5])
    transform: Literal["none", "rewrite", "multi-query", "hyde", "decompose"] | None = None
    filters: SearchFilters | None = None


class SearchHit(BaseModel):
    chunk_id: str = Field(examples=["c_1a2b3c4d5e6f"])
    source: str = Field(examples=["billing-policy.md"])
    label: str = Field(examples=["billing-policy.md · Payment terms"])
    text: str
    score: float = Field(examples=[0.8312])
    retriever: str = Field(examples=["hybrid"])
    metadata: dict[str, Any] = Field(default_factory=dict)


class SearchResponse(BaseModel):
    results: list[SearchHit]
    queries: list[str] = Field(default_factory=list)
    latency_ms: float = Field(examples=[12.4])


class ChatOptions(BaseModel):
    top_k: int | None = Field(default=None, ge=1, le=50)
    route: Literal["auto", "documents", "sql", "web", "calculator", "chat"] | None = None
    prompt: str | None = Field(default=None, max_length=80, examples=["answer@v2"])
    transform: Literal["none", "rewrite", "multi-query", "hyde", "decompose"] | None = None
    web: bool | None = None


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000, examples=["What is the late payment fee?"])
    session_id: str | None = Field(default=None, max_length=64)
    stream: bool = False
    options: ChatOptions | None = None


# ---- sessions
class SessionCreate(BaseModel):
    title: str | None = Field(default=None, max_length=200, examples=["Billing questions"])


class SessionOut(Open):
    id: str = Field(examples=["sess_4e8a1f"])
    title: str | None = None
    created_at: Any = None
    updated_at: Any = None
    message_count: int = 0


# ---- feedback, eval, admin
class FeedbackCreate(BaseModel):
    request_id: str = Field(min_length=3, max_length=64, examples=["req_3f9c2a7d1b8e4f60a2c1"])
    rating: Literal["up", "down"]
    comment: str | None = Field(default=None, max_length=2000, examples=["Cited the right clause"])


class FeedbackOut(BaseModel):
    id: str
    request_id: str
    rating: str
    created_at: str


class EvalRequest(BaseModel):
    dataset: str = Field(default="golden", max_length=80, pattern=r"^[A-Za-z0-9_\-]+$")


class StatsOut(Open):
    documents: int = 0
    chunks: int = 0
    sessions: int = 0
    requests_24h: int = 0
    tokens_24h: int = 0
    cost_24h: float = 0.0
    cache_hit_rate: float = 0.0
    guard_blocks_24h: int = 0
    feedback: dict[str, int] = Field(default_factory=lambda: {"up": 0, "down": 0})
    by_day: list[dict[str, Any]] = Field(default_factory=list)


class InfoOut(BaseModel):
    name: str = "docthread"
    version: str = Field(examples=["1.0.0"])
    mode: str = Field(examples=["mock"])
    llm: str = Field(examples=["fake:gpt-4o-mini"])
    embedder: str = Field(examples=["hash:384"])
    vector_store: str = Field(examples=["memory"])
    features: dict[str, Any] = Field(default_factory=dict)
    oidc_login_url: str | None = None
    grafana_url: str | None = None


class HealthOut(BaseModel):
    status: str = Field(examples=["ok"])
    checks: dict[str, Any] = Field(default_factory=dict)
