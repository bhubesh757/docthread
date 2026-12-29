"""Every YAML file under deploy/ and .github/ parses (Helm templates are Go templates: skipped)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from deploy_paths import CHART, DEPLOY, GITHUB, ROOT

YAML_FILES = sorted(
    p
    for base in (DEPLOY, GITHUB)
    for p in [*base.rglob("*.yaml"), *base.rglob("*.yml")]
    if CHART / "templates" not in p.parents
)


def test_found_files():
    assert len(YAML_FILES) > 20


@pytest.mark.parametrize("path", YAML_FILES, ids=lambda p: str(p.relative_to(ROOT)))
def test_yaml_parses(path: Path):
    docs = list(yaml.safe_load_all(path.read_text(encoding="utf-8")))
    assert docs, f"{path} is empty"


def test_json_files_parse():
    for p in [*DEPLOY.rglob("*.json"), CHART / "values.schema.json"]:
        json.loads(p.read_text(encoding="utf-8"))


def _workflows() -> dict[str, dict]:
    return {p.name: yaml.safe_load(p.read_text()) for p in (GITHUB / "workflows").glob("*.yml")}


def test_expected_workflows_exist():
    assert {"ci.yml", "security.yml", "docker.yml", "helm.yml", "release.yml", "deploy.yml"} <= set(
        _workflows()
    )


def test_workflows_set_minimal_permissions_and_pin_actions():
    for name, wf in _workflows().items():
        assert wf.get("permissions") == {"contents": "read"}, (
            f"{name}: top-level permissions must be read-only"
        )
        for job_name, job in wf["jobs"].items():
            for step in job.get("steps", []):
                uses = step.get("uses")
                if uses:
                    assert "@" in uses and not uses.endswith(("@main", "@master")), (
                        f"{name}/{job_name}: {uses}"
                    )


def test_ci_runs_both_ai_gates():
    ci = (GITHUB / "workflows" / "ci.yml").read_text()
    assert "python -m docthread.guardrails.redteam --min-detection 0.85 --max-false-alarm 0.10" in ci
    assert "python -m docthread.evaluation.gate" in ci and "--min-refusal 0.8" in ci


def test_deploy_uses_environments_and_atomic_upgrade():
    wf = _workflows()["deploy.yml"]
    trigger = wf.get("on") or wf.get(True)  # PyYAML reads the key `on` as True
    assert "workflow_dispatch" in trigger
    job = wf["jobs"]["deploy"]
    assert "environment" in job
    assert "--atomic" in yaml.safe_dump(job)


def test_dependabot_covers_every_ecosystem():
    eco = {u["package-ecosystem"] for u in yaml.safe_load((GITHUB / "dependabot.yml").read_text())["updates"]}
    assert {"pip", "npm", "docker", "github-actions"} <= eco


def test_chart_assets_are_copies_of_the_sources():
    assert (CHART / "files" / "docthread-alerts.yaml").read_text() == (
        DEPLOY / "prometheus" / "rules" / "docthread-alerts.yaml"
    ).read_text()
    for src in (DEPLOY / "grafana" / "dashboards").glob("*.json"):
        assert (CHART / "files" / "dashboards" / src.name).read_text() == src.read_text(), (
            f"{src.name} differs: run `make dashboards`"
        )
