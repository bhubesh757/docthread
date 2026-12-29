"""Sanity checks for deploy/compose/compose.yaml (no Docker needed)."""

from __future__ import annotations

import yaml
from deploy_paths import DEPLOY, ROOT

COMPOSE = DEPLOY / "compose" / "compose.yaml"


def services() -> dict[str, dict]:
    return yaml.safe_load(COMPOSE.read_text())["services"]


def test_all_services_present():
    assert {
        "api",
        "worker",
        "scheduler",
        "web",
        "mcp",
        "postgres",
        "redis",
        "qdrant",
        "prometheus",
        "grafana",
        "otel-collector",
        "ollama",
        "keycloak",
        "api-mock",
        "web-mock",
    } <= set(services())


def test_every_service_has_a_profile():
    for name, svc in services().items():
        assert svc.get("profiles"), f"{name} has no profile"


def test_mock_profile_needs_only_api_and_web():
    mock = {n for n, s in services().items() if "mock" in s["profiles"]}
    assert mock == {"api-mock", "web-mock"}
    for name in mock:
        deps = set(services()[name].get("depends_on") or {})
        assert deps <= mock


def test_dependencies_exist_and_share_a_profile():
    svcs = services()
    for name, svc in svcs.items():
        for dep in svc.get("depends_on") or {}:
            assert dep in svcs, f"{name} depends on unknown {dep}"
            assert set(svcs[dep]["profiles"]) & set(svc["profiles"]), f"{name} -> {dep} profile mismatch"


def test_data_stores_have_healthchecks():
    for name in ("postgres", "redis", "qdrant", "prometheus", "grafana", "api"):
        assert "healthcheck" in services()[name], name


def test_mounted_files_exist():
    for name, svc in services().items():
        for vol in svc.get("volumes", []):
            src = vol.split(":")[0]
            if src.startswith("."):
                assert (COMPOSE.parent / src).resolve().exists(), f"{name}: {src} missing"


def test_app_containers_are_hardened():
    for name in ("api", "worker", "scheduler", "mcp", "api-mock"):
        svc = services()[name]
        assert svc.get("read_only") is True and "ALL" in svc.get("cap_drop", []), name


def test_env_example_has_no_real_secrets():
    text = (DEPLOY / "compose" / ".env.example").read_text()
    assert "sk-" not in text and "BEGIN PRIVATE KEY" not in text
    assert "COMPOSE_PROFILES=full" in text


def test_dockerfile_targets_and_non_root():
    text = (ROOT / "Dockerfile").read_text()
    assert "AS api" in text and "AS worker" in text
    assert "USER 10001:10001" in text and "HEALTHCHECK" in text and "org.opencontainers.image.source" in text
    assert "docthread.api.app:create_app" in text and "docthread.workers.worker" in text
