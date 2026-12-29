"""Typed response models that mirror docs/dev/API_CONTRACT.md.

Every model allows extra fields, so a newer server that adds a field never breaks an older SDK.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class DocThreadModel(BaseModel):
    """Base model: tolerant of unknown fields, easy to dump back to JSON."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)


# --- auth -------------------------------------------------------------------------------------------------
class Token(DocThreadModel):
    access_token: str
    token_type: str = "bearer"  # noqa: S105 - the OAuth token type name
    expires_in: int = 900


class Me(DocThreadModel):
    user_id: str
    tenant_id: str
    role: str
    groups: list[str] = Field(default_factory=list)
    auth_method: str = ""
    permissions: list[str] = Field(default_factory=list)


# --- chat ---------------------------------------------------------------------------------------------------
class Citation(DocThreadModel):
    chunk_id: str = ""
    source: str = ""
    label: str = ""
    quote: str = ""
    score: float = 0.0


class Usage(DocThreadModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    model: str = ""


class Answer(DocThreadModel):
    answer: str
    citations: list[Citation] = Field(default_factory=list)
    confidence: float = 0.0
    route: str = "documents"
    grounded: bool = True
    grounding_score: float = 1.0
    cached: bool = False
    refused: bool = False
    usage: Usage = Field(default_factory=Usage)
    request_id: str = ""
    session_id: str | None = None
    trace: list[dict[str, Any]] = Field(default_factory=list)
    latency_ms: float = 0.0
    suggestions: list[str] = Field(default_factory=list)


# --- stream events ------------------------------------------------------------------------------------------
class StreamEvent(DocThreadModel):
    """Base class of every typed SSE event. ``event`` is the SSE event name."""

    event: str


class MetaEvent(StreamEvent):
    event: Literal["meta"] = "meta"
    request_id: str = ""
    session_id: str | None = None


class RouteEvent(StreamEvent):
    event: Literal["route"] = "route"
    route: str = ""
    reason: str = ""


class RetrievalEvent(StreamEvent):
    event: Literal["retrieval"] = "retrieval"
    count: int = 0
    queries: list[str] = Field(default_factory=list)


class TokenEvent(StreamEvent):
    event: Literal["token"] = "token"
    text: str = ""


class SourcesEvent(StreamEvent):
    event: Literal["sources"] = "sources"
    citations: list[Citation] = Field(default_factory=list)


class DoneEvent(StreamEvent):
    event: Literal["done"] = "done"
    answer: Answer


class ErrorEvent(StreamEvent):
    event: Literal["error"] = "error"
    code: str = "error"
    message: str = ""


class UnknownEvent(StreamEvent):
    """An event name this SDK version does not know yet. ``data`` holds the raw payload."""

    data: Any = None


# --- search -------------------------------------------------------------------------------------------------
class SearchHit(DocThreadModel):
    chunk_id: str = ""
    source: str = ""
    label: str = ""
    text: str = ""
    score: float = 0.0
    retriever: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class SearchResponse(DocThreadModel):
    results: list[SearchHit] = Field(default_factory=list)
    queries: list[str] = Field(default_factory=list)
    latency_ms: float = 0.0

    def __iter__(self):  # type: ignore[override]
        return iter(self.results)

    def __len__(self) -> int:
        return len(self.results)


# --- documents and jobs -------------------------------------------------------------------------------------
class DocumentInfo(DocThreadModel):
    source: str
    chunks: int = 0
    groups: list[str] = Field(default_factory=list)
    file_type: str = ""
    content_hash: str = ""
    ingested_at: str | None = None


class DocumentChunk(DocThreadModel):
    id: str = ""
    text: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class DocumentDetail(DocumentInfo):
    """One source. ``chunk_list`` is filled when the server returns chunks (``include_chunks=True``)."""

    chunk_list: list[DocumentChunk] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _split_chunks(cls, data: Any) -> Any:
        # The server may send ``chunks`` as a count or as the list itself; accept both.
        if not isinstance(data, dict):
            return data
        data = dict(data)
        if isinstance(data.get("chunks_detail"), list):
            data["chunk_list"] = data.pop("chunks_detail")
        if isinstance(data.get("chunks"), list):
            items = data.pop("chunks")
            data["chunk_list"] = items
            data["chunks"] = len(items)
        return data


class IngestResult(DocThreadModel):
    source: str
    chunks: int = 0
    skipped: bool = False
    pii_found: dict[str, int] = Field(default_factory=dict)
    pii_action: str = ""
    file_type: str = ""
    content_hash: str = ""
    warnings: list[str] = Field(default_factory=list)


class Job(DocThreadModel):
    id: str
    kind: str = ""
    status: Literal["queued", "running", "succeeded", "failed"] | str = "queued"
    attempts: int = 0
    result: Any = None
    error: str | None = None
    created_at: str | None = None
    updated_at: str | None = None

    @property
    def done(self) -> bool:
        return self.status in ("succeeded", "failed")


class UploadAccepted(DocThreadModel):
    """202 answer of an async upload: poll ``job_id`` (or pass ``wait=True``)."""

    job_id: str
    source: str = ""
    status: str = "queued"


# --- sessions -----------------------------------------------------------------------------------------------
class Message(DocThreadModel):
    role: str
    content: str = ""
    sources: list[Any] = Field(default_factory=list)
    request_id: str | None = None
    created_at: str | None = None


class Session(DocThreadModel):
    id: str
    title: str = ""
    created_at: str | None = None
    updated_at: str | None = None
    message_count: int = 0


class SessionDetail(Session):
    messages: list[Message] = Field(default_factory=list)


# --- admin --------------------------------------------------------------------------------------------------
class Tenant(DocThreadModel):
    id: str
    name: str = ""
    created_at: str | None = None
    settings: dict[str, Any] = Field(default_factory=dict)


class TenantCreated(DocThreadModel):
    tenant: Tenant
    owner_api_key: str


class User(DocThreadModel):
    id: str
    email: str = ""
    role: str = "member"
    groups: list[str] = Field(default_factory=list)
    disabled: bool = False
    created_at: str | None = None


class Group(DocThreadModel):
    id: str = ""
    name: str
    description: str = ""


class APIKey(DocThreadModel):
    id: str
    name: str = ""
    prefix: str = ""
    role: str | None = None
    groups: list[str] = Field(default_factory=list)
    created_at: str | None = None
    expires_at: str | None = None
    revoked: bool = False


class CreatedAPIKey(DocThreadModel):
    """Returned once by ``api_keys.create``: ``key`` is never shown again, store it now."""

    id: str
    name: str = ""
    prefix: str = ""
    key: str


class DayStat(DocThreadModel):
    day: str = ""
    requests: int = 0
    tokens: int = 0
    cost: float = 0.0


class FeedbackCounts(DocThreadModel):
    up: int = 0
    down: int = 0


class Stats(DocThreadModel):
    documents: int = 0
    chunks: int = 0
    sessions: int = 0
    requests_24h: int = 0
    tokens_24h: int = 0
    cost_24h: float = 0.0
    cache_hit_rate: float = 0.0
    guard_blocks_24h: int = 0
    feedback: FeedbackCounts = Field(default_factory=FeedbackCounts)
    by_day: list[DayStat] = Field(default_factory=list)


class AuditEntry(DocThreadModel):
    id: str | int | None = None
    created_at: str | None = None
    user_id: str | None = None
    action: str = ""
    target: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    request_id: str | None = None


class EvalReport(DocThreadModel):
    """One evaluation run. ``metrics`` holds the numeric scores (hit_rate, recall, mrr, faithfulness...)."""

    id: str = ""
    dataset: str = "golden"
    metrics: dict[str, float] = Field(default_factory=dict)
    thresholds: dict[str, float] = Field(default_factory=dict)
    passed: bool | None = None
    created_at: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _from_summary(cls, data: Any) -> Any:
        # The server reports ``{run_id, summary: {...}}``; expose it as ``id`` and numeric ``metrics``.
        if not isinstance(data, dict):
            return data
        data = dict(data)
        if not data.get("id") and data.get("run_id"):
            data["id"] = data["run_id"]
        summary = data.get("summary")
        if not data.get("metrics") and isinstance(summary, dict):
            data["metrics"] = {
                k: float(v)
                for k, v in summary.items()
                if isinstance(v, int | float) and not isinstance(v, bool)
            }
        return data


class Info(DocThreadModel):
    name: str = "docthread"
    version: str = ""
    mode: str = ""
    llm: Any = None
    embedder: Any = None
    vector_store: Any = None
    features: Any = Field(default_factory=list)

    def has_feature(self, name: str) -> bool:
        """True when ``features`` (a list of names or a dict of flags) enables ``name``."""
        feats = self.features
        if isinstance(feats, dict):
            return bool(feats.get(name))
        return name in (feats or [])


class Health(DocThreadModel):
    status: str = "ok"
    checks: dict[str, Any] = Field(default_factory=dict)
