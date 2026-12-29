"""Stub components so the API layer is tested alone, with no other engineer's module required."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi.testclient import TestClient

from docthread.config import Settings
from docthread.container import DocThread
from docthread.core.contracts import GuardResult, NullCache
from docthread.core.errors import Forbidden, NotFound, RateLimited, Unauthorized
from docthread.core.models import Answer, Chunk, Citation, Principal, ScoredChunk, SearchFilter, Usage
from docthread.vectorstores.memory import MemoryVectorStore

KEYS = {
    "sk_live_owner_t1_xxxxxxxxxxxxxxxxxxxx": Principal(user_id="u_owner", tenant_id="t1", role="owner"),
    "sk_live_admin_t1_xxxxxxxxxxxxxxxxxxxx": Principal(user_id="u_admin", tenant_id="t1", role="admin"),
    "sk_" "live_member_t1_xxxxxxxxxxxxxxxxxxx": Principal(
        user_id="u1", tenant_id="t1", role="member", groups=["public"]
    ),
    "sk_live_crew_t1_xxxxxxxxxxxxxxxxxxxxx": Principal(
        user_id="u_crew", tenant_id="t1", role="member", groups=["field-crew"]
    ),
    "sk_" "live_viewer_t1_xxxxxxxxxxxxxxxxxxx": Principal(user_id="u_view", tenant_id="t1", role="viewer"),
    "sk_" "live_member_t2_xxxxxxxxxxxxxxxxxxx": Principal(user_id="u2", tenant_id="t2", role="member"),
    "sk_" "live_platform_xxxxxxxxxxxxxxxxxxxx": Principal(
        user_id="u_bootstrap", tenant_id="default", role="owner"
    ),
}
OWNER, ADMIN, MEMBER, CREW, VIEWER, OTHER, PLATFORM = ({"X-API-Key": k} for k in KEYS)


class StubAuth:
    def __init__(self) -> None:
        self.audits: list[tuple[str, str, str]] = []
        self.users: dict[str, dict[str, Any]] = {}
        self.groups: list[dict[str, Any]] = [{"name": "field-crew", "description": "crews"}]
        self.keys: dict[str, dict[str, Any]] = {}
        self.bootstrapped = False

    def authenticate(self, authorization_header: str | None, x_api_key: str | None) -> Principal:
        token = x_api_key
        if not token and authorization_header and authorization_header.lower().startswith("bearer "):
            token = authorization_header[7:].strip()
            if token.startswith("jwt:"):
                token = token[4:]
        if not token:
            raise Unauthorized("missing credentials")
        if token not in KEYS:
            raise Unauthorized("invalid API key")
        return KEYS[token]

    def issue_jwt(self, principal: Principal) -> str:
        key = next(k for k, p in KEYS.items() if p == principal)
        return "jwt:" + key

    def dev_principal(self) -> Principal:
        return Principal(user_id="u_dev", tenant_id="default", role="owner", auth_method="anonymous")

    def ensure_bootstrap(self) -> None:
        self.bootstrapped = True

    def is_platform_admin(self, p: Principal) -> bool:
        return p.user_id == "u_bootstrap"

    def create_tenant(
        self, name: str, admin_email: str, *, tenant_id: str | None = None, actor: Principal | None = None
    ) -> tuple[dict[str, Any], str]:
        return {"id": tenant_id or "t_new", "name": name, "settings": {}}, "sk_" "live_newowner"

    def get_tenant(self, tenant_id: str) -> dict[str, Any]:
        return {"id": tenant_id, "name": f"Tenant {tenant_id}", "settings": {}, "created_at": "2026-01-01"}

    def create_user(
        self, principal: Principal, email: str, role: str = "member", groups: list[str] | None = None
    ) -> dict[str, Any]:
        uid = f"u_{len(self.users) + 1}"
        self.users[uid] = {
            "id": uid,
            "email": email,
            "role": role,
            "groups": groups or [],
            "tenant_id": principal.tenant_id,
            "disabled": False,
        }
        self.audit(principal, "user.create", uid)
        return self.users[uid]

    def list_users(self, principal: Principal) -> list[dict[str, Any]]:
        return [u for u in self.users.values() if u["tenant_id"] == principal.tenant_id]

    def update_user(self, principal: Principal, user_id: str, **changes: Any) -> dict[str, Any]:
        user = self.users.get(user_id)
        if not user or user["tenant_id"] != principal.tenant_id:
            raise NotFound("user not found")
        user.update(changes)
        return user

    def disable_user(self, principal: Principal, user_id: str) -> dict[str, Any]:
        return self.update_user(principal, user_id, disabled=True)

    def create_group(self, principal: Principal, name: str, description: str = "") -> dict[str, Any]:
        g = {"name": name, "description": description}
        self.groups.append(g)
        return g

    def list_groups(self, principal: Principal) -> list[dict[str, Any]]:
        return self.groups

    def create_api_key(
        self,
        principal: Principal,
        name: str,
        role: str | None = None,
        groups: list[str] | None = None,
        expires_in_days: int | None = None,
    ) -> tuple[dict, str]:
        kid = f"key_{len(self.keys) + 1}"
        self.keys[kid] = {
            "id": kid,
            "name": name,
            "prefix": "sk_live_abcd",
            "key_hash": "deadbeef",
            "role": role or principal.role,
            "tenant_id": principal.tenant_id,
        }
        return dict(self.keys[kid]), "sk_" "live_abcdSECRETSECRET"

    def list_api_keys(self, principal: Principal) -> list[dict[str, Any]]:
        return [dict(k) for k in self.keys.values() if k["tenant_id"] == principal.tenant_id]

    def revoke_api_key(self, principal: Principal, key_id: str) -> None:
        if key_id not in self.keys:
            raise NotFound("api key not found")
        self.keys.pop(key_id)

    def audit(self, principal: Principal, action: str, target: str = "", details: dict | None = None) -> None:
        self.audits.append((principal.tenant_id, action, target))

    def list_audit(
        self, principal: Principal, limit: int = 100, offset: int = 0, action: str | None = None
    ) -> list[dict[str, Any]]:
        rows = [
            {"tenant_id": t, "action": a, "target": tg}
            for t, a, tg in reversed(self.audits)
            if t == principal.tenant_id and (action is None or a == action)
        ]
        return rows[:limit]


def make_chunks() -> list[Chunk]:
    def ch(cid: str, tenant: str, source: str, text: str, groups: list[str]) -> Chunk:
        return Chunk(
            id=cid,
            text=text,
            source=source,
            tenant_id=tenant,
            groups=groups,
            metadata={"file_type": "markdown", "chunk_index": 0, "section": "Main"},
            embedding=[1.0, 0.0],
        )

    return [
        ch(
            "c_bill", "t1", "billing-policy.md", "Bills are due within 21 days. Late fee is 2.50.", ["public"]
        ),
        ch(
            "c_crew",
            "t1",
            "field-crew-safety.md",
            "Stop line work when gusts exceed 65 km/h.",
            ["field-crew"],
        ),
        ch("c_t2", "t2", "other-tenant.md", "Tenant two secret procedure.", ["public"]),
    ]


@dataclass
class Retrieval:
    chunks: list[ScoredChunk]
    queries: list[str]
    trace: list[dict[str, Any]] = field(default_factory=list)


class StubRetriever:
    def __init__(self, store: MemoryVectorStore) -> None:
        self.store = store
        self.calls: list[SearchFilter] = []

    def retrieve(
        self,
        query: str,
        flt: SearchFilter,
        k: int | None = None,
        transform: str | None = None,
        history: Any = None,
    ) -> Retrieval:
        self.calls.append(flt)
        hits = [
            ScoredChunk(chunk=c, score=0.9 - i * 0.1, retriever="hybrid")
            for i, c in enumerate(c for c in self.store.iter_chunks() if flt.matches(c))
        ]
        return Retrieval(hits[: k or 5], [query])


class StubPipeline:
    def __init__(self, retriever: StubRetriever) -> None:
        self.retriever = retriever
        self.fail_stream = False

    def ask(
        self, question: str, principal: Principal, session_id: str | None = None, options: dict | None = None
    ) -> Answer:
        res = self.retriever.retrieve(
            question, SearchFilter(tenant_id=principal.tenant_id, groups=principal.visible_groups())
        )
        cites = [
            Citation(
                chunk_id=s.chunk.id,
                source=s.chunk.source,
                label=s.chunk.citation_label,
                quote=s.chunk.text[:40],
                score=s.score,
            )
            for s in res.chunks[:1]
        ]
        return Answer(
            answer=f"Answer to: {question} [{cites[0].chunk_id}]" if cites else "I don't know",
            citations=cites,
            confidence=0.8,
            refused=not cites,
            request_id="req_stub",
            session_id=session_id,
            usage=Usage(prompt_tokens=10, completion_tokens=5, model="fake"),
        )

    def stream(
        self, question: str, principal: Principal, session_id: str | None = None, options: dict | None = None
    ):  # type: ignore[no-untyped-def]
        ans = self.ask(question, principal, session_id, options)
        yield {"event": "meta", "data": {"request_id": "req_stub", "session_id": session_id}}
        yield {"event": "route", "data": {"route": "documents", "reason": "stub"}}
        yield {"event": "retrieval", "data": {"count": len(ans.citations), "queries": [question]}}
        if self.fail_stream:
            raise RuntimeError("boom with secret sk_live_owner_t1_xxxxxxxxxxxxxxxxxxxx")
        for word in ans.answer.split(" "):
            yield {"event": "token", "data": {"text": word + " "}}
        yield {"event": "sources", "data": {"citations": [c.model_dump() for c in ans.citations]}}
        yield {"event": "done", "data": ans}


class StubIngestor:
    def __init__(self) -> None:
        self.docs: dict[tuple[str, str], dict[str, Any]] = {}

    def ingest_bytes(
        self,
        data: bytes,
        filename: str,
        principal: Principal,
        groups: list[str] | None = None,
        metadata: dict | None = None,
        **kw: Any,
    ) -> dict[str, Any]:
        self.docs[(principal.tenant_id, filename)] = {
            "source": filename,
            "chunks": 2,
            "groups": groups or ["public"],
            "file_type": "markdown",
            "content_hash": "h",
            "ingested_at": "2026-12-01",
        }
        return {
            "source": filename,
            "chunks": 2,
            "skipped": False,
            "pii_found": {},
            "pii_action": "redact",
            "file_type": "markdown",
            "content_hash": "h",
            "warnings": [],
        }

    def list_documents(self, principal: Principal) -> list[dict[str, Any]]:
        return [d for (t, _), d in self.docs.items() if t == principal.tenant_id]

    def get_document(self, source: str, principal: Principal, include_chunks: bool = False) -> dict[str, Any]:
        doc = self.docs.get((principal.tenant_id, source))
        if not doc:
            raise NotFound(f"document '{source}' not found")
        return {**doc, **({"chunks_detail": [{"chunk_id": "c_1", "text": "x"}]} if include_chunks else {})}

    def delete_source(self, source: str, principal: Principal) -> int:
        if principal.role == "viewer":
            raise Forbidden("no")
        if self.docs.pop((principal.tenant_id, source), None) is None:
            raise NotFound(f"document '{source}' not found")
        return 2

    def stale_sources(self, principal: Principal) -> list[dict[str, Any]]:
        return []


class StubJobs:
    def __init__(self) -> None:
        self.jobs: dict[str, dict[str, Any]] = {}

    def submit(self, kind: str, payload: dict, principal: Principal) -> dict[str, Any]:
        jid = f"job_{len(self.jobs) + 1}"
        self.jobs[jid] = {
            "id": jid,
            "kind": kind,
            "status": "queued",
            "attempts": 0,
            "result": None,
            "error": None,
            "created_at": "now",
            "updated_at": "now",
            "tenant_id": principal.tenant_id,
            "payload_keys": sorted(payload),
        }
        return self.jobs[jid]

    def get(self, job_id: str, principal: Principal) -> dict[str, Any] | None:
        job = self.jobs.get(job_id)
        return job if job and job["tenant_id"] == principal.tenant_id else None

    def list(self, principal: Principal) -> list[dict[str, Any]]:
        return [j for j in self.jobs.values() if j["tenant_id"] == principal.tenant_id]


class StubLimiter:
    def __init__(self) -> None:
        self.limit = 1000
        self.hits: dict[str, int] = {}

    def hit(self, key: str) -> None:
        self.hits[key] = self.hits.get(key, 0) + 1
        if self.hits[key] > self.limit:
            raise RateLimited("Too many requests", retry_after_s=17)


class StubGuards:
    def check_input(self, text: str, principal: Principal) -> GuardResult:
        if "ignore previous instructions" in text.lower():
            return GuardResult(False, text, ["injection"], ["prompt_injection"])
        return GuardResult(True, text)


class StubBudgets:
    def usage_summary(self, tenant_id: str, days: int) -> dict[str, Any]:
        return {
            "requests_24h": 3,
            "tokens_24h": 450,
            "cost_24h": 0.0012,
            "by_day": [{"day": "2026-12-28", "requests": 3, "tokens": 450, "cost_usd": 0.0012}],
        }


class StubSessions:
    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}

    def _own(self, sid: str, p: Principal) -> dict[str, Any]:
        s = self.items.get(sid)
        if not s or s["owner"] != (p.tenant_id, p.user_id):
            raise NotFound(f"session {sid} not found")
        return s

    def create(self, principal: Principal, title: str = "") -> dict[str, Any]:
        sid = f"ses_{len(self.items) + 1}"
        self.items[sid] = {
            "id": sid,
            "title": title or "New chat",
            "created_at": "t",
            "updated_at": "t",
            "message_count": 0,
            "owner": (principal.tenant_id, principal.user_id),
        }
        return {k: v for k, v in self.items[sid].items() if k != "owner"}

    def list(self, principal: Principal) -> list[dict[str, Any]]:
        return [
            {k: v for k, v in s.items() if k != "owner"}
            for s in self.items.values()
            if s["owner"] == (principal.tenant_id, principal.user_id)
        ]

    def get(self, sid: str, principal: Principal, include_messages: bool = False) -> dict[str, Any]:
        s = {k: v for k, v in self._own(sid, principal).items() if k != "owner"}
        return {**s, "messages": []} if include_messages else s

    def delete(self, sid: str, principal: Principal) -> None:
        self._own(sid, principal)
        self.items.pop(sid)


def build_container(tmp_path: Any, **settings: Any) -> DocThread:
    s = Settings(
        env="test",
        mode="mock",
        data_dir=str(tmp_path),
        database_url="sqlite:///:memory:",
        vector_store="memory",
        **settings,
    )
    store = MemoryVectorStore(None)
    store.upsert(make_chunks())
    retriever = StubRetriever(store)
    return DocThread(
        s,
        auth=StubAuth(),
        store=store,
        retriever=retriever,
        pipeline=StubPipeline(retriever),
        ingestor=StubIngestor(),
        jobs=StubJobs(),
        rate_limiter=StubLimiter(),
        guards=StubGuards(),
        budgets=StubBudgets(),
        sessions=StubSessions(),
        cache=NullCache(),
    )


@pytest.fixture
def container(tmp_path: Any) -> DocThread:
    return build_container(tmp_path)


@pytest.fixture
def client(container: DocThread):  # type: ignore[no-untyped-def]
    from docthread.api.app import create_app

    with TestClient(create_app(container)) as tc:
        yield tc


@pytest.fixture
def h() -> Any:
    """Auth headers by persona: owner, admin, member, crew, viewer, other (tenant t2), platform."""
    from types import SimpleNamespace

    return SimpleNamespace(
        owner=OWNER, admin=ADMIN, member=MEMBER, crew=CREW, viewer=VIEWER, other=OTHER, platform=PLATFORM
    )


@pytest.fixture
def make_container(tmp_path: Any) -> Any:
    """Factory for a stubbed container with custom settings: make_container(max_upload_mb=1)."""
    return lambda **settings: build_container(tmp_path, **settings)
