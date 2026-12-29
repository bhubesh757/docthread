"""Structured JSON logs with request context and secret redaction.

Every record carries timestamp, level, logger, message, request_id, tenant_id and user_id so a log
line can be joined with its trace and its metrics. A filter scrubs API keys, bearer tokens, JWTs and
password-like fields before anything is written.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

from docthread.observability.context import request_id_var, tenant_var, user_var

_HANDLER_NAME = "docthread-json"
REDACTED = "[REDACTED]"

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"sk_(live|test)_[A-Za-z0-9_\-]{6,}"), "sk_\\1_" + REDACTED),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-~+/]+=*"), "\\1" + REDACTED),
    (re.compile(r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]*"), REDACTED),
    (
        re.compile(
            r"(?i)((?:password|passwd|secret|api[_-]?key|x-api-key|authorization|token)"
            r"[\"']?\s*[:=]\s*[\"']?)([^\s\"',;}]+)"
        ),
        "\\1" + REDACTED,
    ),
]

_STD_ATTRS = set(vars(logging.makeLogRecord({}))) | {"message", "asctime", "color_message", "taskName"}


def redact(text: str) -> str:
    """Remove anything that looks like a credential from a string."""
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: (REDACTED if _secret_key(str(k)) else _redact_value(v)) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_redact_value(v) for v in value]
    return value


def _secret_key(key: str) -> bool:
    k = key.lower().replace("-", "_")
    return any(w in k for w in ("password", "secret", "api_key", "authorization", "token", "plaintext"))


class RedactingFilter(logging.Filter):
    """Rewrites msg/args so secrets never reach a handler."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a bad format string must not kill logging
            message = str(record.msg)
        record.msg = redact(message)
        record.args = None
        for key, value in list(vars(record).items()):
            if key not in _STD_ATTRS:
                setattr(record, key, REDACTED if _secret_key(key) else _redact_value(value))
        return True


class ContextFilter(logging.Filter):
    """Adds request_id, tenant_id and user_id from the request context vars."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = getattr(record, "request_id", "") or request_id_var.get()
        record.tenant_id = getattr(record, "tenant_id", "") or tenant_var.get()
        record.user_id = getattr(record, "user_id", "") or user_var.get()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": getattr(record, "request_id", ""),
            "tenant_id": getattr(record, "tenant_id", ""),
            "user_id": getattr(record, "user_id", ""),
        }
        for key, value in vars(record).items():
            if key not in _STD_ATTRS and key not in out:
                out[key] = value
        if record.exc_info:
            out["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else ""
            out["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(out, default=str)


class TextFormatter(logging.Formatter):
    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)-7s %(name)s [%(request_id)s] %(message)s")


def configure_logging(settings: Any = None, *, stream: Any = None) -> logging.Handler:
    """Install one JSON (or text) handler on the root logger. Safe to call more than once."""
    level = str(getattr(settings, "log_level", "INFO")).upper()
    as_json = bool(getattr(settings, "log_json", True))
    root = logging.getLogger()
    for h in list(root.handlers):
        if h.get_name() == _HANDLER_NAME:
            root.removeHandler(h)
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.set_name(_HANDLER_NAME)
    handler.addFilter(ContextFilter())
    handler.addFilter(RedactingFilter())
    handler.setFormatter(JsonFormatter() if as_json else TextFormatter())
    root.addHandler(handler)
    root.setLevel(level)
    for noisy in ("uvicorn.access", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel("WARNING")
    return handler
