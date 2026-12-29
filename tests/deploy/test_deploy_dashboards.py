"""Dashboards and alerts only use metric names that src/docthread/observability/metrics.py really exports."""

from __future__ import annotations

import json
import re

import yaml
from deploy_paths import DEPLOY, ROOT
from prometheus_client import Counter, Gauge, Histogram

from docthread.observability import metrics

METRIC = re.compile(r"\b(docthread_[a-z0-9_]+)")
BUILTIN = {"up"}
REQUIRED_BOARDS = {"DocThread AI Overview", "LLM Usage and Cost", "AI Quality and Safety", "Ingestion"}


def exported_names() -> set[str]:
    """Sample names Prometheus will see for every metric object in metrics.py."""
    names: set[str] = set()
    for obj in vars(metrics).values():
        if isinstance(obj, Counter):
            base = obj._name.removesuffix("_total")
            names |= {base + "_total", base + "_created"}
        elif isinstance(obj, Histogram):
            names |= {obj._name + s for s in ("_bucket", "_sum", "_count", "_created")}
        elif isinstance(obj, Gauge):
            names.add(obj._name)
    return names


def dashboards() -> dict[str, dict]:
    return {
        p.name: json.loads(p.read_text()) for p in sorted((DEPLOY / "grafana" / "dashboards").glob("*.json"))
    }


def exprs(board: dict) -> list[str]:
    return [t["expr"] for p in board["panels"] for t in p.get("targets", [])]


def alert_rules() -> list[dict]:
    data = yaml.safe_load((DEPLOY / "prometheus" / "rules" / "docthread-alerts.yaml").read_text())
    return [r for g in data["groups"] for r in g["rules"]]


def test_exported_names_cover_known_metrics():
    names = exported_names()
    assert {"docthread_http_requests_total", "docthread_grounding_score_bucket", "docthread_eval_score"} <= names


def test_required_dashboards_exist_with_panels():
    titles = {b["title"]: b for b in dashboards().values()}
    assert set(titles) >= REQUIRED_BOARDS
    for b in titles.values():
        assert b["uid"] and len([p for p in b["panels"] if p["type"] != "row"]) >= 6
        ids = [p["id"] for p in b["panels"]]
        assert len(ids) == len(set(ids)), f"duplicate panel ids in {b['title']}"


def test_every_dashboard_metric_exists():
    names = exported_names() | BUILTIN
    for fname, board in dashboards().items():
        for expr in exprs(board):
            for m in METRIC.findall(expr):
                assert m in names, f"{fname}: unknown metric {m} in {expr}"


def test_dashboards_use_the_datasource_variable():
    for fname, board in dashboards().items():
        assert board["templating"]["list"][0]["name"] == "datasource"
        for p in board["panels"]:
            if p["type"] != "row":
                assert p["datasource"]["uid"] == "${datasource}", fname


def test_panels_fit_the_grid():
    for board in dashboards().values():
        for p in board["panels"]:
            g = p["gridPos"]
            assert g["x"] + g["w"] <= 24


def test_every_alert_metric_exists_and_has_runbook():
    names = exported_names() | BUILTIN
    rules = alert_rules()
    for r in rules:
        for m in METRIC.findall(r["expr"]):
            assert m in names, f"{r['alert']}: unknown metric {m}"
        assert r["annotations"]["runbook_url"].startswith("docs/16-observability-grafana.md#")
        assert r["labels"]["severity"] in {"warning", "critical"}


def test_required_alerts_present():
    names = {r["alert"] for r in alert_rules()}
    assert {
        "DocThreadHighLatencyP95",
        "DocThreadHigh5xxRate",
        "DocThreadGuardrailBlockSpike",
        "DocThreadGroundingLow",
        "DocThreadCostBurnAboveBudget",
        "DocThreadCircuitOpen",
        "DocThreadQueueStale",
        "DocThreadEvalScoreDrop",
        "DocThreadNegativeFeedbackHigh",
    } <= names
    by = {r["alert"]: r["expr"] for r in alert_rules()}
    assert "> 4" in by["DocThreadHighLatencyP95"] and "> 0.02" in by["DocThreadHigh5xxRate"]
    assert "> 600" in by["DocThreadQueueStale"] and "> 0.3" in by["DocThreadNegativeFeedbackHigh"]


def test_docs_have_an_anchor_for_every_alert():
    doc = ROOT / "docs" / "16-observability-grafana.md"
    if not doc.exists():
        return
    text = doc.read_text().lower()
    for r in alert_rules():
        assert f"### {r['alert'].lower()}" in text, f"docs/16 has no section for {r['alert']}"
