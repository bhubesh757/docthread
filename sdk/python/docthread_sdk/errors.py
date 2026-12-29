"""Exception hierarchy for the DocThread SDK.

Every non-2xx response from the API carries a JSON body like
``{"error": {"code": "rate_limited", "message": "...", "details": {}, "request_id": "req_..."}}``.
:func:`error_from_response` turns that body into the most specific exception below, so callers can write::

    try:
        client.chat.ask("...")
    except RateLimitError as exc:
        time.sleep(exc.retry_after or 1)
"""

from __future__ import annotations

from typing import Any


class DocThreadError(Exception):
    """Base class for every error raised by the SDK."""


class DocThreadConnectionError(DocThreadError):
    """The API could not be reached (DNS, refused connection, TLS, read timeout)."""


class DocThreadTimeoutError(DocThreadConnectionError):
    """The request took longer than the client timeout."""


class JobFailedError(DocThreadError):
    """An ingestion or re-index job finished with status ``failed`` (or timed out while waiting)."""

    def __init__(self, message: str, job: Any = None) -> None:
        super().__init__(message)
        self.job = job


class DocThreadAPIError(DocThreadError):
    """The API answered with a non-2xx status. Holds the parsed error body."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        code: str = "error",
        details: dict[str, Any] | None = None,
        request_id: str | None = None,
        body: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.details = details or {}
        self.request_id = request_id
        self.body = body

    def __str__(self) -> str:
        rid = f" (request_id={self.request_id})" if self.request_id else ""
        return f"[{self.status_code} {self.code}] {self.message}{rid}"

    def __repr__(self) -> str:
        name = type(self).__name__
        return f"{name}(status_code={self.status_code}, code={self.code!r}, message={self.message!r})"


class BadRequestError(DocThreadAPIError):
    """400: the request was malformed."""


class AuthenticationError(DocThreadAPIError):
    """401: missing, invalid or expired credentials."""


class PermissionDeniedError(DocThreadAPIError):
    """403: authenticated, but the role or groups do not allow this action."""


class NotFoundError(DocThreadAPIError):
    """404: the resource does not exist or is not visible to the caller's tenant/groups."""


class ConflictError(DocThreadAPIError):
    """409: the resource already exists or changed."""


class UnsupportedFileError(DocThreadAPIError):
    """415: the uploaded file type is not supported."""


class ValidationError(DocThreadAPIError):
    """422: the body failed validation (also used for ``pii_rejected``)."""


class GuardrailBlockedError(DocThreadAPIError):
    """The input or output guard blocked the request (prompt injection, policy, PII)."""


class RateLimitError(DocThreadAPIError):
    """429: too many requests. ``retry_after`` is the server's ``Retry-After`` in seconds, if sent."""

    def __init__(self, message: str, *, retry_after: float | None = None, **kwargs: Any) -> None:
        super().__init__(message, **kwargs)
        self.retry_after = retry_after


class BudgetExceededError(RateLimitError):
    """429 with code ``budget_exceeded``: the tenant spent its daily token or cost budget."""


class ServerError(DocThreadAPIError):
    """5xx: the server or an upstream model provider failed."""


class StreamError(DocThreadAPIError):
    """An ``error`` event arrived in the middle of a streamed answer."""


_BY_CODE: dict[str, type[DocThreadAPIError]] = {
    "guardrail_blocked": GuardrailBlockedError,
    "budget_exceeded": BudgetExceededError,
    "rate_limited": RateLimitError,
    "unauthorized": AuthenticationError,
    "forbidden": PermissionDeniedError,
    "not_found": NotFoundError,
    "validation_failed": ValidationError,
    "pii_rejected": ValidationError,
    "unsupported_file": UnsupportedFileError,
}

_BY_STATUS: dict[int, type[DocThreadAPIError]] = {
    400: BadRequestError,
    401: AuthenticationError,
    403: PermissionDeniedError,
    404: NotFoundError,
    409: ConflictError,
    415: UnsupportedFileError,
    422: ValidationError,
    429: RateLimitError,
}


def error_class(status_code: int, code: str | None) -> type[DocThreadAPIError]:
    """Pick the exception class: the stable error code wins, then the HTTP status."""
    if code and code in _BY_CODE:
        return _BY_CODE[code]
    if status_code in _BY_STATUS:
        return _BY_STATUS[status_code]
    if status_code >= 500:
        return ServerError
    return DocThreadAPIError


def build_error(
    status_code: int,
    body: Any,
    *,
    request_id: str | None = None,
    retry_after: float | None = None,
    fallback_message: str = "",
) -> DocThreadAPIError:
    """Build an exception from a status code and a decoded JSON body (or raw text)."""
    err = body.get("error") if isinstance(body, dict) and isinstance(body.get("error"), dict) else {}
    if not err and isinstance(body, dict) and "detail" in body:  # plain FastAPI error shape
        err = {"message": str(body["detail"])}
    code = str(err.get("code") or ("server_error" if status_code >= 500 else "error"))
    text = body.strip()[:500] if isinstance(body, str) else ""
    message = str(err.get("message") or fallback_message or text or f"HTTP {status_code}")
    rid = err.get("request_id") or request_id
    cls = error_class(status_code, code)
    kwargs: dict[str, Any] = {
        "status_code": status_code,
        "code": code,
        "details": err.get("details") or {},
        "request_id": rid,
        "body": body,
    }
    if issubclass(cls, RateLimitError):
        return cls(message, retry_after=retry_after, **kwargs)
    return cls(message, **kwargs)
