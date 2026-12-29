"""OpenTelemetry tracing, switched on by DOCTHREAD_OTEL_ENDPOINT. A no-op when OTel is not installed.

`span(name, **attrs)` works everywhere: with OTel configured it creates a real span, otherwise it
does nothing, so library code can always call it.

LangSmith / Langfuse: they read their own env vars (LANGCHAIN_TRACING_V2, LANGCHAIN_API_KEY,
LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, LANGFUSE_HOST). DocThread passes them through untouched and
`tracing_status()` reports whether they are set (never their values).
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

log = logging.getLogger("docthread.tracing")
_STATE: dict[str, Any] = {"enabled": False, "tracer": None}
_PASSTHROUGH = (
    "LANGCHAIN_TRACING_V2",
    "LANGCHAIN_API_KEY",
    "LANGSMITH_API_KEY",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_HOST",
)


def setup_tracing(settings: Any, app: Any = None, service_name: str = "docthread-api") -> bool:
    """Configure an OTLP exporter and FastAPI auto-instrumentation. Returns True when tracing is on."""
    endpoint = getattr(settings, "otel_endpoint", None)
    if not endpoint:
        return False
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except ImportError:
        log.warning(
            "DOCTHREAD_OTEL_ENDPOINT is set but opentelemetry is not installed; pip install 'docthread[otel]'"
        )
        return False
    if not _STATE["enabled"]:
        provider = TracerProvider(
            resource=Resource.create(
                {"service.name": service_name, "deployment.environment": str(settings.env)}
            )
        )
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=_traces_url(endpoint))))
        trace.set_tracer_provider(provider)
        _STATE.update(enabled=True, tracer=trace.get_tracer("docthread"))
    if app is not None:
        try:
            from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

            FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,readyz,metrics")
        except ImportError:
            log.info("opentelemetry-instrumentation-fastapi not installed; manual spans only")
    return True


def _traces_url(endpoint: str) -> str:
    endpoint = endpoint.rstrip("/")
    return endpoint if endpoint.endswith("/v1/traces") else endpoint + "/v1/traces"


@contextmanager
def span(name: str, **attrs: Any) -> Iterator[Any]:
    """Start a span when tracing is on; otherwise yield None and do nothing."""
    tracer = _STATE["tracer"]
    if tracer is None:
        yield None
        return
    with tracer.start_as_current_span(name) as s:
        for k, v in attrs.items():
            if v is not None:
                s.set_attribute(k, v if isinstance(v, str | int | float | bool) else str(v))
        yield s


def tracing_status() -> dict[str, Any]:
    return {
        "otel": bool(_STATE["enabled"]),
        "passthrough": {k: bool(os.environ.get(k)) for k in _PASSTHROUGH},
    }
