"""Asynchronous client with the same surface as :class:`~docthread_sdk.Client`; every call is awaited.

>>> async with AsyncClient(api_key="sk_live_...") as client:
...     answer = await client.chat.ask("What is the late fee?")
...     async for event in client.chat.stream("And the cap?"):
...         ...
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

import httpx

from . import _base as b
from .client import _checked, _job_shape
from .errors import AuthenticationError, DocThreadConnectionError, DocThreadTimeoutError, JobFailedError
from .models import (
    Answer,
    APIKey,
    AuditEntry,
    CreatedAPIKey,
    DocumentDetail,
    DocumentInfo,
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


class AsyncClient:
    """Async twin of :class:`~docthread_sdk.Client`, built on ``httpx.AsyncClient``."""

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
        transport: httpx.AsyncBaseTransport | None = None,
        http_client: httpx.AsyncClient | None = None,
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
        self._http = http_client or httpx.AsyncClient(timeout=timeout, transport=transport)
        self._sleep = asyncio.sleep
        self._refresh_lock = asyncio.Lock()
        self.auth = AsyncAuthResource(self)
        self.chat = AsyncChatResource(self)
        self.documents = AsyncDocumentsResource(self)
        self.jobs = AsyncJobsResource(self)
        self.sessions = AsyncSessionsResource(self)
        self.feedback = AsyncFeedbackResource(self)
        self.admin = AsyncAdminResource(self)
        self.eval = AsyncEvalResource(self)

    async def close(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> AsyncClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    @property
    def base_url(self) -> str:
        return self.config.base_url

    async def info(self) -> Info:
        return Info.model_validate(await self._json("GET", "/v1/info", auth=False))

    async def health(self, ready: bool = False) -> Health:
        data = await self._json("GET", "/readyz" if ready else "/healthz", auth=False)
        return Health.model_validate(data if isinstance(data, dict) else {"status": str(data)})

    async def search(
        self,
        query: str,
        top_k: int = 5,
        filters: Mapping[str, Any] | None = None,
        transform: str | None = None,
    ) -> SearchResponse:
        body = b.clean(
            {
                "query": query,
                "top_k": top_k,
                "filters": dict(filters) if filters else None,
                "transform": transform,
            }
        )
        return SearchResponse.model_validate(await self._json("POST", "/v1/search", json=body))

    async def prompts(self) -> Any:
        return await self._json("GET", "/v1/prompts")

    # --- transport --------------------------------------------------------------------------------------
    async def _ensure_token(self, path: str) -> None:
        if path == b.TOKEN_PATH or not self.config.needs_refresh():
            return
        async with self._refresh_lock:
            if self.config.needs_refresh():
                await self.auth.refresh()

    async def _send(
        self,
        method: str,
        path: str,
        *,
        auth: bool = True,
        stream: bool = False,
        accept: str | None = None,
        **kw: Any,
    ) -> httpx.Response:
        if auth:
            await self._ensure_token(path)
        attempt, refreshed = 0, False
        while True:
            headers = self.config.headers(auth=auth)
            if accept:
                headers["Accept"] = accept
            request = self._http.build_request(method, self.config.url(path), headers=headers, **kw)
            try:
                response = await self._http.send(request, stream=stream)
            except httpx.TimeoutException as exc:
                if self.config.should_retry(attempt, method, None, exc):
                    await self._sleep(self.config.retry_delay(attempt, None))
                    attempt += 1
                    continue
                raise DocThreadTimeoutError(f"{method} {path} timed out after {self.config.timeout}s") from exc
            except httpx.TransportError as exc:
                if self.config.should_retry(attempt, method, None, exc):
                    await self._sleep(self.config.retry_delay(attempt, None))
                    attempt += 1
                    continue
                raise DocThreadConnectionError(f"Could not reach {self.config.base_url}: {exc}") from exc
            if response.is_success:
                return response
            if stream:
                await response.aread()
                await response.aclose()
            if (
                response.status_code == 401
                and auth
                and self.config.auto_refresh
                and self.config.api_key
                and not refreshed
                and path != b.TOKEN_PATH
            ):
                refreshed = True
                await self.auth.refresh()
                continue
            if self.config.should_retry(attempt, method, response, None):
                await self._sleep(self.config.retry_delay(attempt, response))
                attempt += 1
                continue
            b.raise_for_error(response)

    async def _json(self, method: str, path: str, *, auth: bool = True, **kw: Any) -> Any:
        response = await self._send(method, path, auth=auth, **kw)
        if response.status_code == 204 or not response.content:
            return None
        return b.decode_body(response)

    @asynccontextmanager
    async def _stream(self, method: str, path: str, **kw: Any) -> AsyncIterator[httpx.Response]:
        response = await self._send(method, path, stream=True, accept="text/event-stream", **kw)
        try:
            yield response
        finally:
            await response.aclose()


class _AsyncResource:
    def __init__(self, client: AsyncClient) -> None:
        self._c = client


class AsyncAuthResource(_AsyncResource):
    async def token(self, api_key: str | None = None) -> Token:
        key = api_key or self._c.config.api_key
        if not key:
            raise AuthenticationError(
                "An api_key is required to request a token", status_code=401, code="unauthorized"
            )
        return Token.model_validate(
            await self._c._json("POST", b.TOKEN_PATH, json={"api_key": key}, auth=False)
        )

    async def refresh(self) -> Token:
        token = await self.token()
        self._c.config.store_token(token.access_token, token.expires_in)
        return token

    async def me(self) -> Me:
        return Me.model_validate(await self._c._json("GET", "/v1/auth/me"))


class AsyncChatResource(_AsyncResource):
    async def ask(self, question: str, session_id: str | None = None, **options: Any) -> Answer:
        body = b.chat_body(question, session_id, False, options)
        return Answer.model_validate(await self._c._json("POST", "/v1/chat", json=body))

    async def stream(
        self, question: str, session_id: str | None = None, *, raise_errors: bool = False, **options: Any
    ) -> AsyncIterator[StreamEvent]:
        body = b.chat_body(question, session_id, True, options)
        parser = SSEParser()
        async with self._c._stream("POST", "/v1/chat", json=body) as response:
            async for chunk in response.aiter_bytes():
                for raw in parser.feed(chunk):
                    yield _checked(to_event(raw), raise_errors)
            for raw in parser.flush():
                yield _checked(to_event(raw), raise_errors)


class AsyncDocumentsResource(_AsyncResource):
    async def upload(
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
        files, form = b.upload_parts(path_or_bytes, filename, groups, metadata)
        params = {"sync": "true"} if sync else None
        data = await self._c._json("POST", "/v1/documents", files=files, data=form, params=params)
        if isinstance(data, dict) and "job_id" not in data and "source" in data:
            return IngestResult.model_validate(data)
        accepted = UploadAccepted.model_validate(data)
        if not wait:
            return accepted
        job = await self._c.jobs.wait(accepted.job_id, poll_interval=poll_interval, timeout=wait_timeout)
        return b.ingest_from_job(job)

    async def list(self) -> list[DocumentInfo]:
        return [DocumentInfo.model_validate(d) for d in await self._c._json("GET", "/v1/documents") or []]

    async def get(self, source: str, include_chunks: bool = False) -> DocumentDetail:
        params = {"include_chunks": "true"} if include_chunks else None
        data = await self._c._json("GET", f"/v1/documents/{b.seg(source)}", params=params)
        return DocumentDetail.model_validate(data)

    async def delete(self, source: str) -> None:
        await self._c._json("DELETE", f"/v1/documents/{b.seg(source)}")

    async def reindex(
        self, sources: list[str] | None = None, wait: bool = False, wait_timeout: float = 600.0
    ) -> Job:
        data = await self._c._json("POST", "/v1/documents/reindex", json=b.clean({"sources": sources}))
        job = Job.model_validate(_job_shape(data))
        return await self._c.jobs.wait(job.id, timeout=wait_timeout) if wait else job

    async def stale(self) -> list[DocumentInfo]:
        return [
            DocumentInfo.model_validate(d) for d in await self._c._json("GET", "/v1/documents/stale") or []
        ]


class AsyncJobsResource(_AsyncResource):
    async def list(self) -> list[Job]:
        return [Job.model_validate(j) for j in await self._c._json("GET", "/v1/jobs") or []]

    async def get(self, job_id: str) -> Job:
        return Job.model_validate(await self._c._json("GET", f"/v1/jobs/{b.seg(job_id)}"))

    async def wait(self, job_id: str, poll_interval: float = 0.5, timeout: float = 300.0) -> Job:
        deadline = time.monotonic() + timeout
        interval = poll_interval
        while True:
            job = await self.get(job_id)
            if job.status == "succeeded":
                return job
            if job.status == "failed":
                raise JobFailedError(f"Job {job_id} failed: {job.error or 'unknown error'}", job=job)
            if time.monotonic() >= deadline:
                raise JobFailedError(f"Timed out after {timeout}s waiting for job {job_id}", job=job)
            await self._c._sleep(interval)
            interval = b.next_poll_interval(interval)


class AsyncSessionsResource(_AsyncResource):
    async def create(self, title: str | None = None) -> Session:
        return Session.model_validate(
            await self._c._json("POST", "/v1/sessions", json=b.clean({"title": title}))
        )

    async def list(self) -> list[Session]:
        return [Session.model_validate(s) for s in await self._c._json("GET", "/v1/sessions") or []]

    async def get(self, session_id: str) -> SessionDetail:
        return SessionDetail.model_validate(await self._c._json("GET", f"/v1/sessions/{b.seg(session_id)}"))

    async def delete(self, session_id: str) -> None:
        await self._c._json("DELETE", f"/v1/sessions/{b.seg(session_id)}")


class AsyncFeedbackResource(_AsyncResource):
    async def send(self, request_id: str, rating: str, comment: str | None = None) -> Any:
        if rating not in ("up", "down"):
            raise ValueError("rating must be 'up' or 'down'")
        body = b.clean({"request_id": request_id, "rating": rating, "comment": comment})
        return await self._c._json("POST", "/v1/feedback", json=body)


class AsyncEvalResource(_AsyncResource):
    async def run(self, dataset: str = "golden") -> EvalReport:
        return EvalReport.model_validate(
            await self._c._json("POST", "/v1/eval/run", json={"dataset": dataset})
        )

    async def runs(self) -> list[EvalReport]:
        return [EvalReport.model_validate(r) for r in await self._c._json("GET", "/v1/eval/runs") or []]


class AsyncUsersResource(_AsyncResource):
    async def list(self) -> list[User]:
        return [User.model_validate(u) for u in await self._c._json("GET", "/v1/users") or []]

    async def create(self, email: str, role: str = "member", groups: list[str] | None = None) -> User:
        body = {"email": email, "role": role, "groups": groups or []}
        return User.model_validate(await self._c._json("POST", "/v1/users", json=body))

    async def update(
        self,
        user_id: str,
        *,
        role: str | None = None,
        groups: list[str] | None = None,
        disabled: bool | None = None,
    ) -> User:
        body = b.clean({"role": role, "groups": groups, "disabled": disabled})
        return User.model_validate(await self._c._json("PATCH", f"/v1/users/{b.seg(user_id)}", json=body))

    async def delete(self, user_id: str) -> None:
        await self._c._json("DELETE", f"/v1/users/{b.seg(user_id)}")


class AsyncGroupsResource(_AsyncResource):
    async def list(self) -> list[Group]:
        return [Group.model_validate(g) for g in await self._c._json("GET", "/v1/groups") or []]

    async def create(self, name: str, description: str = "") -> Group:
        body = {"name": name, "description": description}
        return Group.model_validate(await self._c._json("POST", "/v1/groups", json=body))


class AsyncAPIKeysResource(_AsyncResource):
    async def list(self) -> list[APIKey]:
        return [APIKey.model_validate(k) for k in await self._c._json("GET", "/v1/api-keys") or []]

    async def create(
        self,
        name: str,
        role: str | None = None,
        groups: list[str] | None = None,
        expires_in_days: int | None = None,
    ) -> CreatedAPIKey:
        body = b.clean({"name": name, "role": role, "groups": groups, "expires_in_days": expires_in_days})
        return CreatedAPIKey.model_validate(await self._c._json("POST", "/v1/api-keys", json=body))

    async def revoke(self, key_id: str) -> None:
        await self._c._json("DELETE", f"/v1/api-keys/{b.seg(key_id)}")


class AsyncTenantsResource(_AsyncResource):
    async def create(self, name: str, admin_email: str) -> TenantCreated:
        body = {"name": name, "admin_email": admin_email}
        return TenantCreated.model_validate(await self._c._json("POST", "/v1/tenants", json=body))

    async def current(self) -> Tenant:
        return Tenant.model_validate(await self._c._json("GET", "/v1/tenants/current"))


class AsyncAdminResource(_AsyncResource):
    def __init__(self, client: AsyncClient) -> None:
        super().__init__(client)
        self.users = AsyncUsersResource(client)
        self.groups = AsyncGroupsResource(client)
        self.api_keys = AsyncAPIKeysResource(client)
        self.tenants = AsyncTenantsResource(client)

    async def stats(self) -> Stats:
        return Stats.model_validate(await self._c._json("GET", "/v1/admin/stats"))

    async def audit(self, limit: int | None = None) -> list[AuditEntry]:
        params = {"limit": limit} if limit else None
        data = await self._c._json("GET", "/v1/admin/audit", params=params) or []
        items = data.get("items", []) if isinstance(data, dict) else data
        return [AuditEntry.model_validate(a) for a in items]
