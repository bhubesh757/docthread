"""One error hierarchy. The API maps each to a status code and a stable error code."""

from __future__ import annotations

from typing import Any


class DocThreadError(Exception):
    status_code = 500
    code = "internal_error"

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class ValidationFailed(DocThreadError):
    status_code = 422
    code = "validation_failed"


class NotFound(DocThreadError):
    status_code = 404
    code = "not_found"


class Unauthorized(DocThreadError):
    status_code = 401
    code = "unauthorized"


class Forbidden(DocThreadError):
    status_code = 403
    code = "forbidden"


class GuardrailBlocked(DocThreadError):
    status_code = 400
    code = "guardrail_blocked"


class RateLimited(DocThreadError):
    status_code = 429
    code = "rate_limited"

    def __init__(
        self, message: str, *, retry_after_s: int = 60, details: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message, details=details)
        self.retry_after_s = retry_after_s


class BudgetExceeded(RateLimited):
    code = "budget_exceeded"


class ProviderError(DocThreadError):
    status_code = 502
    code = "provider_error"


class CircuitOpen(ProviderError):
    status_code = 503
    code = "circuit_open"


class UnsupportedFile(DocThreadError):
    status_code = 415
    code = "unsupported_file"


class PIIRejected(DocThreadError):
    status_code = 422
    code = "pii_rejected"
