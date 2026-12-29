"""Pieces shared by the sync :class:`~docthread_sdk.Client` and the :class:`~docthread_sdk.AsyncClient`.

Nothing here does I/O: it holds configuration, builds headers and request bodies, decides whether and how
long to wait before a retry, and turns error responses into exceptions. Keeping it pure keeps both clients
identical in behaviour and easy to test.
"""

from __future__ import annotations

import email.utils
import json
import os
import random
import time
from collections.abc import Mapping
from pathlib import Path
from typing import IO, Any
from urllib.parse import quote

import httpx

from ._version import USER_AGENT
from .errors import DocThreadAPIError, build_error
from .models import IngestResult, Job

DEFAULT_BASE_URL = "http://localhost:8000"
RETRY_STATUSES = frozenset({429, 502, 503, 504})
IDEMPOTENT = frozenset({"GET", "HEAD", "OPTIONS", "DELETE", "PUT"})
TOKEN_PATH = "/v1/auth/token"  # noqa: S105 - a URL path, not a secret
REFRESH_MARGIN_S = 30.0

FileInput = str | os.PathLike[str] | bytes | IO[bytes]


class ClientConfig:
    """Resolved settings. Arguments win over the ``DOCTHREAD_BASE_URL`` / ``DOCTHREAD_API_KEY`` environment."""

    def __init__(
        self,
        base_url: str | None,
        api_key: str | None,
        token: str | None,
        timeout: float,
        max_retries: int,
        auto_refresh: bool,
        backoff_base: float,
        backoff_max: float,
        max_retry_wait: float,
        headers: Mapping[str, str] | None,
    ) -> None:
        self.base_url = (base_url or os.environ.get("DOCTHREAD_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.api_key = api_key or os.environ.get("DOCTHREAD_API_KEY") or None
        self.timeout = timeout
        self.max_retries = max(0, int(max_retries))
        self.auto_refresh = auto_refresh
        self.backoff_base = backoff_base
        self.backoff_max = backoff_max
        self.max_retry_wait = max_retry_wait
        self.extra_headers = dict(headers or {})
        self.token = token
        self.token_expires_at: float | None = None

    # --- auth -----------------------------------------------------------------------------------------
    def needs_refresh(self, now: float | None = None) -> bool:
        """True when auto-refresh is on and the JWT is missing or about to expire."""
        if not (self.auto_refresh and self.api_key):
            return False
        if not self.token or self.token_expires_at is None:
            return True
        return (now or time.time()) >= self.token_expires_at - REFRESH_MARGIN_S

    def store_token(self, token: str, expires_in: int | float) -> None:
        self.token = token
        self.token_expires_at = time.time() + float(expires_in)

    def headers(self, *, auth: bool = True) -> dict[str, str]:
        out = {"User-Agent": USER_AGENT, "Accept": "application/json", **self.extra_headers}
        if auth:
            credential = self.token or self.api_key
            if credential:
                out["Authorization"] = f"Bearer {credential}"
        return out

    # --- retries --------------------------------------------------------------------------------------
    def should_retry(
        self, attempt: int, method: str, response: httpx.Response | None, exc: Exception | None
    ) -> bool:
        if attempt >= self.max_retries:
            return False
        if response is not None:
            if response.status_code not in RETRY_STATUSES:
                return False
            wait = retry_after_seconds(response)
            return wait is None or wait <= self.max_retry_wait
        if isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout):
            return True  # the request never reached the server, safe for any method
        return isinstance(exc, httpx.TransportError) and method.upper() in IDEMPOTENT

    def retry_delay(self, attempt: int, response: httpx.Response | None) -> float:
        """Honour ``Retry-After`` when sent, else exponential backoff with jitter."""
        if response is not None:
            wait = retry_after_seconds(response)
            if wait is not None:
                return max(0.0, wait)
        backoff = min(self.backoff_max, self.backoff_base * (2**attempt))
        return backoff * (0.5 + random.random() / 2)

    def url(self, path: str) -> str:
        return path if path.startswith("http") else f"{self.base_url}{path}"


def retry_after_seconds(response: httpx.Response) -> float | None:
    """Parse ``Retry-After`` given as seconds or as an HTTP date."""
    value = response.headers.get("retry-after")
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, when.timestamp() - time.time())


def decode_body(response: httpx.Response) -> Any:
    try:
        return response.json()
    except (json.JSONDecodeError, ValueError):
        return response.text


def raise_for_error(response: httpx.Response) -> None:
    """Raise the matching :class:`DocThreadAPIError` subclass for any non-2xx response."""
    if response.is_success:
        return
    raise to_error(response, decode_body(response))


def to_error(response: httpx.Response, body: Any) -> DocThreadAPIError:
    return build_error(
        response.status_code,
        body,
        request_id=response.headers.get("x-request-id"),
        retry_after=retry_after_seconds(response),
        fallback_message=body if isinstance(body, str) and body else response.reason_phrase,
    )


def seg(value: str) -> str:
    """URL-encode one path segment (source names may contain spaces or slashes)."""
    return quote(str(value), safe="")


def clean(mapping: Mapping[str, Any]) -> dict[str, Any]:
    """Drop ``None`` values so optional fields are simply not sent."""
    return {k: v for k, v in mapping.items() if v is not None}


def chat_body(
    question: str, session_id: str | None, stream: bool, options: Mapping[str, Any]
) -> dict[str, Any]:
    body: dict[str, Any] = {"question": question, "stream": stream}
    if session_id:
        body["session_id"] = session_id
    opts = clean(options)
    if opts:
        body["options"] = opts
    return body


def read_file(path_or_bytes: FileInput, filename: str | None) -> tuple[str, bytes]:
    """Return ``(filename, content)`` for a path, raw bytes or an open binary file."""
    if isinstance(path_or_bytes, bytes | bytearray):
        if not filename:
            raise ValueError("filename is required when uploading raw bytes")
        return filename, bytes(path_or_bytes)
    if isinstance(path_or_bytes, str | os.PathLike):
        path = Path(path_or_bytes)
        return filename or path.name, path.read_bytes()
    data = path_or_bytes.read()
    name = filename or Path(str(getattr(path_or_bytes, "name", "upload.bin"))).name
    return name, data


def upload_parts(
    path_or_bytes: FileInput,
    filename: str | None,
    groups: list[str] | str | None,
    metadata: Mapping[str, Any] | None,
) -> tuple[dict[str, tuple[str, bytes]], dict[str, str]]:
    name, content = read_file(path_or_bytes, filename)
    form: dict[str, str] = {}
    if groups:
        form["groups"] = groups if isinstance(groups, str) else ",".join(groups)
    if metadata:
        form["metadata"] = json.dumps(dict(metadata))
    return {"file": (name, content)}, form


def ingest_from_job(job: Job) -> IngestResult | Job:
    """Pull an :class:`IngestResult` out of a finished job when the result has that shape."""
    result = job.result
    if isinstance(result, list) and result and isinstance(result[0], dict):
        result = result[0]
    if isinstance(result, dict) and "source" in result:
        return IngestResult.model_validate(result)
    return job


def next_poll_interval(current: float) -> float:
    return min(2.0, current * 1.5)
