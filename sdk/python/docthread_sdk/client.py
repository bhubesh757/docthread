"""Synchronous client. ``Client`` holds one ``httpx.Client``; use it as a context manager or call close()."""

from __future__ import annotations

import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

import httpx

from . import _base as b
from .errors import (
    AuthenticationError,
    DocThreadConnectionError,
    DocThreadTimeoutError,
    JobFailedError,
    StreamError,
)
from .models import (
    Answer,
    APIKey,
    AuditEntry,
    CreatedAPIKey,
    DocumentDetail,
    DocumentInfo,
    ErrorEvent,
    EvalReport,
    Group,
    Health,
    Info,
    IngestResult,
    Job,
    Me,
    SearchResponse,
    Session,
    SessionDetail,
    Stats,
    StreamEvent,
    Tenant,
    TenantCreated,
    Token,
    UploadAccepted,
    User,
)
from .sse import SSEParser, to_event


class Client:
    """Talk to a DocThread server.

    >>> client = Client("http://localhost:8000", api_key="sk_live_...")
    >>> client.chat.ask("When is a late fee charged?").answer
    """

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        token: str | None = None,
        timeout: float = 30,
        max_retries: int = 3,
        *,
        auto_refresh: bool = False,
        headers: Mapping[str, str] | None = None,
        backoff_base: float = 0.5,
        backoff_max: float = 8.0,
        max_retry_wait: float = 60.0,
        transport: httpx.BaseTransport | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.config = b.ClientConfig(
            base_url,
            api_key,
            token,
            timeout,
            max_retries,
            auto_refresh,
            backoff_base,
            backoff_max,
            max_retry_wait,
            headers,
        )
        self._http = http_client or httpx.Client(timeout=timeout, transport=transport)
        self._sleep = time.sleep
        self.auth = AuthResource(self)
        self.chat = ChatResource(self)
        self.documents = DocumentsResource(self)
        self.jobs = JobsResource(self)
        self.sessions = SessionsResource(self)
        self.feedback = FeedbackResource(self)
        self.admin = AdminResource(self)
        self.eval = EvalResource(self)

    # --- lifecycle --------------------------------------------------------------------------------------
    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def base_url(self) -> str:
        return self.config.base_url

    # --- top-level calls --------------------------------------------------------------------------------
    def info(self) -> Info:
        """``GET /v1/info``: name, version, mode, models and feature flags (no auth needed)."""
        return Info.model_validate(self._json("GET", "/v1/info", auth=False))

    def health(self, ready: bool = False) -> Health:
        """``GET /healthz`` (liveness) or ``/readyz`` (readiness, checks dependencies)."""
        data = self._json("GET", "/readyz" if ready else "/healthz", auth=False)
        return Health.model_validate(data if isinstance(data, dict) else {"status": str(data)})

    def search(
        self,
        query: str,
        top_k: int = 5,
        filters: Mapping[str, Any] | None = None,
        transform: str | None = None,
    ) -> SearchResponse:
        """``POST /v1/search``: hybrid retrieval only (no answer generation)."""
        body = b.clean(
            {
                "query": query,
                "top_k": top_k,
                "filters": dict(filters) if filters else None,
                "transform": transform,
            }
        )
        return SearchResponse.model_validate(self._json("POST", "/v1/search", json=body))

    def prompts(self) -> Any:
        """``GET /v1/prompts``: the prompt registry."""
        return self._json("GET", "/v1/prompts")

    # --- transport --------------------------------------------------------------------------------------
    def _ensure_token(self, path: str) -> None:
        if path != b.TOKEN_PATH and self.config.needs_refresh():
            self.auth.refresh()

    def _send(
        self,
        method: str,
        path: str,
        *,
        auth: bool = True,
        stream: bool = False,
        accept: str | None = None,
        **kw: Any,
    ) -> httpx.Response:
        """Send with retries. Raises a typed error for non-2xx; returns the (possibly streaming) response."""
        if auth:
            self._ensure_token(path)
        attempt, refreshed = 0, False
        while True:
            headers = self.config.headers(auth=auth)
            if accept:
                headers["Accept"] = accept
            request = self._http.build_request(method, self.config.url(path), headers=headers, **kw)
            try:
                response = self._http.send(request, stream=stream)
            except httpx.TimeoutException as exc:
                if self.config.should_retry(attempt, method, None, exc):
                    self._sleep(self.config.retry_delay(attempt, None))
                    attempt += 1
                    continue
                raise DocThreadTimeoutError(f"{method} {path} timed out after {self.config.timeout}s") from exc
            except httpx.TransportError as exc:
                if self.config.should_retry(attempt, method, None, exc):
                    self._sleep(self.config.retry_delay(attempt, None))
                    attempt += 1
                    continue
                raise DocThreadConnectionError(f"Could not reach {self.config.base_url}: {exc}") from exc
            if response.is_success:
                return response
            if stream:
                response.read()
                response.close()
            if (
                response.status_code == 401
                and auth
                and self.config.auto_refresh
                and self.config.api_key
                and not refreshed
                and path != b.TOKEN_PATH
            ):
                refreshed = True
                self.auth.refresh()
                continue
            if self.config.should_retry(attempt, method, response, None):
                self._sleep(self.config.retry_delay(attempt, response))
                attempt += 1
                continue
            b.raise_for_error(response)

    def _json(self, method: str, path: str, *, auth: bool = True, **kw: Any) -> Any:
        response = self._send(method, path, auth=auth, **kw)
        if response.status_code == 204 or not response.content:
            return None
        return b.decode_body(response)

    @contextmanager
    def _stream(self, method: str, path: str, **kw: Any) -> Iterator[httpx.Response]:
        response = self._send(method, path, stream=True, accept="text/event-stream", **kw)
        try:
            yield response
        finally:
            response.close()


class _Resource:
    def __init__(self, client: Client) -> None:
        self._c = client


class AuthResource(_Resource):
    def token(self, api_key: str | None = None) -> Token:
        """Exchange an API key for a short-lived JWT (``POST /v1/auth/token``)."""
        key = api_key or self._c.config.api_key
        if not key:
            raise AuthenticationError(
                "An api_key is required to request a token", status_code=401, code="unauthorized"
            )
        data = self._c._json("POST", b.TOKEN_PATH, json={"api_key": key}, auth=False)
        return Token.model_validate(data)

    def refresh(self) -> Token:
        """Get a new JWT with the configured API key and use it for later calls."""
        token = self.token()
        self._c.config.store_token(token.access_token, token.expires_in)
        return token

    def me(self) -> Me:
        """``GET /v1/auth/me``: who the current credential is."""
        return Me.model_validate(self._c._json("GET", "/v1/auth/me"))


class ChatResource(_Resource):
    def ask(self, question: str, session_id: str | None = None, **options: Any) -> Answer:
        """Ask a question and wait for the full cited answer.

        ``options`` are passed through as ``options`` in the body: ``top_k``, ``route``, ``prompt``,
        ``transform``, ``web``.
        """
        body = b.chat_body(question, session_id, False, options)
        return Answer.model_validate(self._c._json("POST", "/v1/chat", json=body))

    def stream(
        self, question: str, session_id: str | None = None, *, raise_errors: bool = False, **options: Any
    ) -> Iterator[StreamEvent]:
        """Stream an answer as typed events: meta, route, retrieval, token*, sources, done (or error)."""
        body = b.chat_body(question, session_id, True, options)
        parser = SSEParser()
        with self._c._stream("POST", "/v1/chat", json=body) as response:
            for chunk in response.iter_bytes():
                for raw in parser.feed(chunk):
                    yield _checked(to_event(raw), raise_errors)
            for raw in parser.flush():
                yield _checked(to_event(raw), raise_errors)


class DocumentsResource(_Resource):
    def upload(
        self,
        path_or_bytes: b.FileInput,
        filename: str | None = None,
        groups: list[str] | str | None = None,
        metadata: Mapping[str, Any] | None = None,
        wait: bool = True,
        *,
        sync: bool = False,
        poll_interval: float = 0.5,
        wait_timeout: float = 300.0,
    ) -> IngestResult | UploadAccepted | Job:
        """Upload one file. With ``wait=True`` the SDK polls the job and returns its IngestResult."""
        files, form = b.upload_parts(path_or_bytes, filename, groups, metadata)
        params = {"sync": "true"} if sync else None
        data = self._c._json("POST", "/v1/documents", files=files, data=form, params=params)
        if isinstance(data, dict) and "job_id" not in data and "source" in data:
            return IngestResult.model_validate(data)
        accepted = UploadAccepted.model_validate(data)
        if not wait:
            return accepted
        job = self._c.jobs.wait(accepted.job_id, poll_interval=poll_interval, timeout=wait_timeout)
        return b.ingest_from_job(job)

    def list(self) -> list[DocumentInfo]:
        return [DocumentInfo.model_validate(d) for d in self._c._json("GET", "/v1/documents") or []]

    def get(self, source: str, include_chunks: bool = False) -> DocumentDetail:
        params = {"include_chunks": "true"} if include_chunks else None
        return DocumentDetail.model_validate(
            self._c._json("GET", f"/v1/documents/{b.seg(source)}", params=params)
        )

    def delete(self, source: str) -> None:
        self._c._json("DELETE", f"/v1/documents/{b.seg(source)}")

    def reindex(
        self, sources: list[str] | None = None, wait: bool = False, wait_timeout: float = 600.0
    ) -> Job:
        data = self._c._json("POST", "/v1/documents/reindex", json=b.clean({"sources": sources}))
        job = Job.model_validate(_job_shape(data))
        return self._c.jobs.wait(job.id, timeout=wait_timeout) if wait else job

    def stale(self) -> list[DocumentInfo]:
        return [DocumentInfo.model_validate(d) for d in self._c._json("GET", "/v1/documents/stale") or []]


class JobsResource(_Resource):
    def list(self) -> list[Job]:
        return [Job.model_validate(j) for j in self._c._json("GET", "/v1/jobs") or []]

    def get(self, job_id: str) -> Job:
        return Job.model_validate(self._c._json("GET", f"/v1/jobs/{b.seg(job_id)}"))

    def wait(self, job_id: str, poll_interval: float = 0.5, timeout: float = 300.0) -> Job:
        """Poll until the job succeeds (returned) or fails (raises :class:`JobFailedError`)."""
        deadline = time.monotonic() + timeout
        interval = poll_interval
        while True:
            job = self.get(job_id)
            if job.status == "succeeded":
                return job
            if job.status == "failed":
                raise JobFailedError(f"Job {job_id} failed: {job.error or 'unknown error'}", job=job)
            if time.monotonic() >= deadline:
                raise JobFailedError(f"Timed out after {timeout}s waiting for job {job_id}", job=job)
            self._c._sleep(interval)
            interval = b.next_poll_interval(interval)


class SessionsResource(_Resource):
    def create(self, title: str | None = None) -> Session:
        return Session.model_validate(self._c._json("POST", "/v1/sessions", json=b.clean({"title": title})))

    def list(self) -> list[Session]:
        return [Session.model_validate(s) for s in self._c._json("GET", "/v1/sessions") or []]

    def get(self, session_id: str) -> SessionDetail:
        return SessionDetail.model_validate(self._c._json("GET", f"/v1/sessions/{b.seg(session_id)}"))

    def delete(self, session_id: str) -> None:
        self._c._json("DELETE", f"/v1/sessions/{b.seg(session_id)}")


class FeedbackResource(_Resource):
    def send(self, request_id: str, rating: str, comment: str | None = None) -> Any:
        """Thumbs up/down on an answer. ``rating`` is ``"up"`` or ``"down"``."""
        if rating not in ("up", "down"):
            raise ValueError("rating must be 'up' or 'down'")
        body = b.clean({"request_id": request_id, "rating": rating, "comment": comment})
        return self._c._json("POST", "/v1/feedback", json=body)


class EvalResource(_Resource):
    def run(self, dataset: str = "golden") -> EvalReport:
        return EvalReport.model_validate(self._c._json("POST", "/v1/eval/run", json={"dataset": dataset}))

    def runs(self) -> list[EvalReport]:
        return [EvalReport.model_validate(r) for r in self._c._json("GET", "/v1/eval/runs") or []]


class UsersResource(_Resource):
    def list(self) -> list[User]:
        return [User.model_validate(u) for u in self._c._json("GET", "/v1/users") or []]

    def create(self, email: str, role: str = "member", groups: list[str] | None = None) -> User:
        body = {"email": email, "role": role, "groups": groups or []}
        return User.model_validate(self._c._json("POST", "/v1/users", json=body))

    def update(
        self,
        user_id: str,
        *,
        role: str | None = None,
        groups: list[str] | None = None,
        disabled: bool | None = None,
    ) -> User:
        body = b.clean({"role": role, "groups": groups, "disabled": disabled})
        return User.model_validate(self._c._json("PATCH", f"/v1/users/{b.seg(user_id)}", json=body))

    def delete(self, user_id: str) -> None:
        self._c._json("DELETE", f"/v1/users/{b.seg(user_id)}")


class GroupsResource(_Resource):
    def list(self) -> list[Group]:
        return [Group.model_validate(g) for g in self._c._json("GET", "/v1/groups") or []]

    def create(self, name: str, description: str = "") -> Group:
        body = {"name": name, "description": description}
        return Group.model_validate(self._c._json("POST", "/v1/groups", json=body))


class APIKeysResource(_Resource):
    def list(self) -> list[APIKey]:
        return [APIKey.model_validate(k) for k in self._c._json("GET", "/v1/api-keys") or []]

    def create(
        self,
        name: str,
        role: str | None = None,
        groups: list[str] | None = None,
        expires_in_days: int | None = None,
    ) -> CreatedAPIKey:
        """Create a key. The returned ``key`` is shown once; store it in a secret manager."""
        body = b.clean({"name": name, "role": role, "groups": groups, "expires_in_days": expires_in_days})
        return CreatedAPIKey.model_validate(self._c._json("POST", "/v1/api-keys", json=body))

    def revoke(self, key_id: str) -> None:
        self._c._json("DELETE", f"/v1/api-keys/{b.seg(key_id)}")


class TenantsResource(_Resource):
    def create(self, name: str, admin_email: str) -> TenantCreated:
        """Platform bootstrap only: create a tenant and its owner API key."""
        body = {"name": name, "admin_email": admin_email}
        return TenantCreated.model_validate(self._c._json("POST", "/v1/tenants", json=body))

    def current(self) -> Tenant:
        return Tenant.model_validate(self._c._json("GET", "/v1/tenants/current"))


class AdminResource(_Resource):
    def __init__(self, client: Client) -> None:
        super().__init__(client)
        self.users = UsersResource(client)
        self.groups = GroupsResource(client)
        self.api_keys = APIKeysResource(client)
        self.tenants = TenantsResource(client)

    def stats(self) -> Stats:
        return Stats.model_validate(self._c._json("GET", "/v1/admin/stats"))

    def audit(self, limit: int | None = None) -> list[AuditEntry]:
        params = {"limit": limit} if limit else None
        data = self._c._json("GET", "/v1/admin/audit", params=params) or []
        items = data.get("items", []) if isinstance(data, dict) else data
        return [AuditEntry.model_validate(a) for a in items]


def _checked(event: StreamEvent, raise_errors: bool) -> StreamEvent:
    """With ``raise_errors=True`` an ``error`` event becomes a :class:`StreamError` exception."""
    if raise_errors and isinstance(event, ErrorEvent):
        raise StreamError(event.message or "stream failed", status_code=200, code=event.code)
    return event


def _job_shape(data: Any) -> dict[str, Any]:
    """Accept ``{id, ...}`` or ``{job_id, ...}`` for a submitted job."""
    if isinstance(data, dict) and "id" not in data and "job_id" in data:
        return {**data, "id": data["job_id"]}
    return data
