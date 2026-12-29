# syntax=docker/dockerfile:1.7
# DocThread API and worker images (multi-stage). The web app has its own web/Dockerfile.
#
#   docker build --target api    -t docthread-api:dev .
#   docker build --target worker -t docthread-worker:dev .
#
# The same api image also runs the scheduler (`docthread scheduler`) and the MCP server (`docthread mcp --http`).

ARG PYTHON_VERSION=3.12

# ---------------------------------------------------------------- 1. build wheels (has compilers, thrown away)
FROM python:${PYTHON_VERSION}-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY pyproject.toml README.md* ./
COPY src ./src
RUN test -f README.md || echo "# DocThread" > README.md
# Extras: redis queue, Qdrant + pgvector stores, MCP server, OpenTelemetry. Chroma is left out to keep the image small.
RUN pip wheel --wheel-dir /wheels ".[redis,qdrant,pgvector,mcp,otel]"

# ---------------------------------------------------------------- 2. runtime base (no compilers, non-root)
FROM python:${PYTHON_VERSION}-slim AS runtime
ARG VERSION=1.0.0
ARG VCS_REF=unknown
ARG BUILD_DATE=unknown
LABEL org.opencontainers.image.title="docthread" \
      org.opencontainers.image.description="DocThread enterprise RAG platform" \
      org.opencontainers.image.source="https://github.com/bhubesh757/docthread" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${VCS_REF}" \
      org.opencontainers.image.created="${BUILD_DATE}" \
      org.opencontainers.image.vendor="DocThread"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/tmp \
    DOCTHREAD_DATA_DIR=/data \
    DOCTHREAD_DATABASE_URL=sqlite:////data/docthread.db \
    DOCTHREAD_LOG_JSON=true \
    DOCTHREAD_EVAL_DIR=/app/data/eval \
    DOCTHREAD_EVAL_DOCS_DIR=/app/data/sample/docs

RUN groupadd --system --gid 10001 docthread \
 && useradd --system --uid 10001 --gid 10001 --home-dir /app --no-create-home --shell /usr/sbin/nologin docthread

COPY --from=builder /wheels /wheels
RUN pip install --no-index --find-links=/wheels "docthread[redis,qdrant,pgvector,mcp,otel]" \
 && rm -rf /wheels \
 && mkdir -p /app /data \
 && chown -R 10001:10001 /data

WORKDIR /app
# Sample docs (for `docthread seed-demo`) and the golden eval set (for `docthread eval --gate`). Read-only at runtime.
COPY --chown=10001:10001 data/sample ./data/sample
COPY --chown=10001:10001 data/eval ./data/eval

# Only /data (volume) and /tmp need to be writable, so the root filesystem can be mounted read-only.
VOLUME ["/data"]
USER 10001:10001

# ---------------------------------------------------------------- 3a. API (also scheduler + MCP)
FROM runtime AS api
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]
CMD ["uvicorn", "--factory", "docthread.api.app:create_app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--no-server-header"]

# ---------------------------------------------------------------- 3b. ingestion worker
FROM runtime AS worker
# The worker has no HTTP port; the check proves the interpreter and package load. Kubernetes uses its own probes.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import docthread.workers"]
CMD ["python", "-m", "docthread.workers.worker"]
