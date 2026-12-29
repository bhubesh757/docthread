"""Structured logging, secret redaction, tracing no-op and the feedback store."""

from __future__ import annotations

import io
import json
import logging

import pytest

from docthread.config import Settings
from docthread.container import DocThread
from docthread.core.errors import ValidationFailed
from docthread.core.models import Principal
from docthread.observability.context import request_id_var, tenant_var, user_var
from docthread.observability.feedback import FeedbackStore
from docthread.observability.logging import configure_logging, redact
from docthread.observability.tracing import span, tracing_status


@pytest.mark.parametrize(
    "raw",
    [
        "key sk_" "live_abcdefghijklmnopqrstuvwx used",
        "Authorization: Bearer abc.def.ghi",
        "token=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1MSJ9.c2lnbmF0dXJl",
        'password: "hunter2"',
        "x-api-key=sk_" "test_1234567890",
    ],
)
def test_redact_removes_secrets(raw):
    out = redact(raw)
    for secret in ("abcdefghijklmnop", "abc.def.ghi", "eyJzdWIiOiJ1MSJ9", "hunter2", "1234567890"):
        assert secret not in out


def test_json_log_line_has_context_and_no_secrets():
    buf = io.StringIO()
    handler = configure_logging(Settings(env="test", log_json=True, log_level="INFO"), stream=buf)
    tokens = request_id_var.set("req_test1"), tenant_var.set("t1"), user_var.set("u1")
    try:
        logging.getLogger("docthread.test").info(
            "login with %s",
            "sk_" "live_supersecretvalue123456",
            extra={"api_key": "sk_live_x", "route": "/v1/chat"},
        )
    finally:
        for var, tok in zip((request_id_var, tenant_var, user_var), tokens, strict=True):
            var.reset(tok)
    line = json.loads(buf.getvalue().strip().splitlines()[-1])
    assert line["request_id"] == "req_test1" and line["tenant_id"] == "t1" and line["user_id"] == "u1"
    assert line["level"] == "INFO" and line["logger"] == "docthread.test" and "timestamp" in line
    assert "supersecret" not in buf.getvalue() and line["api_key"] == "[REDACTED]"
    assert line["route"] == "/v1/chat"
    logging.getLogger().removeHandler(handler)


def test_configure_logging_is_idempotent():
    root = logging.getLogger()
    h1 = configure_logging(Settings(env="test"), stream=io.StringIO())
    h2 = configure_logging(Settings(env="test"), stream=io.StringIO())
    assert h1 not in root.handlers and h2 in root.handlers
    root.removeHandler(h2)


def test_span_is_noop_without_otel():
    with span("unit", tenant="t1") as s:
        assert s is None
    assert tracing_status()["otel"] is False


def test_feedback_store_counts_per_tenant(tmp_path):
    c = DocThread(Settings(env="test", mode="mock", data_dir=str(tmp_path), database_url="sqlite:///:memory:"))
    fb = FeedbackStore(c)
    p1 = Principal(user_id="u1", tenant_id="t1")
    fb.record(p1, "req_1", "up", "x" * 5000)
    fb.record(p1, "req_2", "down")
    fb.record(Principal(user_id="u2", tenant_id="t2"), "req_3", "up")
    assert fb.counts("t1") == {"up": 1, "down": 1}
    assert fb.counts("t2") == {"up": 1, "down": 0}
    assert len(fb.list("t1")[0]["comment"] or "") <= 2000
    with pytest.raises(ValidationFailed):
        fb.record(p1, "req_4", "sideways")
