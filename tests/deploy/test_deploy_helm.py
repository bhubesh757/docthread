"""Render the Helm chart (skips when the helm binary is not installed) and check the security defaults."""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest
import yaml
from deploy_paths import CHART

HELM = shutil.which("helm") or (shutil.which("helm", path="/tmp/bin"))
pytestmark = pytest.mark.skipif(HELM is None, reason="helm not installed")
ALL_ON = [
    "--set",
    "monitoring.forceCRDs=true",
    "--set",
    "ingress.enabled=true",
    "--set",
    "ingress.tls.enabled=true",
    "--set",
    "ingress.certManager.enabled=true",
    "--set",
    "worker.keda.enabled=true",
    "--set",
    "redis.enabled=true",
    "--set",
    "postgresql.enabled=true",
    "--set",
    "qdrant.enabled=true",
    "--set",
    "scheduler.mode=cronjob",
]


def render(*args: str) -> list[dict]:
    out = subprocess.run(
        [HELM, "template", "rel", str(CHART), "-n", "docthread", "--kube-version", "1.30.0", *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def kinds(docs: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for d in docs:
        out.setdefault(d["kind"], []).append(d)
    return out


def test_lint():
    for values in (None, "values-dev.yaml", "values-production.yaml"):
        cmd = [HELM, "lint", str(CHART), "--kube-version", "1.30.0"]
        if values:
            cmd += ["-f", str(CHART / values)]
        assert subprocess.run(cmd, capture_output=True, text=True).returncode == 0, values


def test_default_render():
    k = kinds(render())
    names = {d["metadata"]["name"] for d in k["Deployment"]}
    assert names == {
        "rel-docthread-api",
        "rel-docthread-worker",
        "rel-docthread-scheduler",
        "rel-docthread-web",
        "rel-docthread-mcp",
    }
    assert "NetworkPolicy" in k and "PodDisruptionBudget" in k and "HorizontalPodAutoscaler" in k
    assert "ServiceMonitor" not in k, "operator objects need the CRDs (or forceCRDs)"
    assert any(d["metadata"]["name"] == "rel-docthread-dashboards" for d in k["ConfigMap"])


def test_pods_are_locked_down():
    for d in render(*ALL_ON):
        spec = d.get("spec", {})
        pod = spec.get("template", {}).get("spec") or spec.get("jobTemplate", {}).get("spec", {}).get(
            "template", {}
        ).get("spec")
        if d["kind"] == "Pod":
            pod = spec
        if not pod:
            continue
        assert pod["securityContext"]["runAsNonRoot"] is True, d["metadata"]["name"]
        for c in pod["containers"]:
            sc = c["securityContext"]
            assert sc["allowPrivilegeEscalation"] is False and sc["readOnlyRootFilesystem"] is True
            assert sc["capabilities"]["drop"] == ["ALL"], d["metadata"]["name"]
            assert "resources" in c


def test_all_options_render():
    k = kinds(render(*ALL_ON))
    for kind in ("CronJob", "ScaledObject", "ServiceMonitor", "PrometheusRule", "StatefulSet", "Ingress"):
        assert kind in k, kind
    assert len(k["StatefulSet"]) == 3
    assert "HorizontalPodAutoscaler" in k  # api still has an HPA
    assert all(h["metadata"]["name"] != "rel-docthread-worker" for h in k["HorizontalPodAutoscaler"])
    ing = k["Ingress"][0]
    assert ing["metadata"]["annotations"]["cert-manager.io/cluster-issuer"] == "letsencrypt-prod"
    paths = [p["path"] for p in ing["spec"]["rules"][0]["http"]["paths"]]
    assert "/v1" in paths and "/" in paths and "/metrics" not in paths


def test_prometheus_rule_uses_budget_value():
    k = kinds(
        render(
            "--set", "monitoring.forceCRDs=true", "--set", "monitoring.prometheusRule.dailyCostBudgetUSD=75"
        )
    )
    text = json.dumps(k["PrometheusRule"][0]["spec"])
    assert "* 86400 > 75" in text


def test_existing_secret_skips_chart_secret():
    k = kinds(render("--set", "secrets.existingSecret=my-secret"))
    assert "Secret" not in k
    env_from = k["Deployment"][0]["spec"]["template"]["spec"]["containers"][0]["envFrom"]
    assert {"secretRef": {"name": "my-secret", "optional": True}} in env_from


def test_openshift_drops_fixed_uids():
    for d in render("--set", "openshift=true"):
        if d["kind"] == "Deployment":
            pod = d["spec"]["template"]["spec"]
            assert "runAsUser" not in pod["securityContext"]
            assert "runAsUser" not in pod["containers"][0]["securityContext"]


def test_schema_rejects_bad_values():
    r = subprocess.run(
        [
            HELM,
            "template",
            "rel",
            str(CHART),
            "--kube-version",
            "1.30.0",
            "--set",
            "config.DOCTHREAD_MODE=banana",
        ],
        capture_output=True,
        text=True,
    )
    assert r.returncode != 0 and "DOCTHREAD_MODE" in r.stderr
