# ruff: noqa: E501  (PromQL strings are clearer on one line)
"""Generate the Grafana dashboards in deploy/grafana/dashboards/ and copy them (plus the alert rules) into the
Helm chart's files/ folder, so the chart and docker compose always ship the same JSON.

    python deploy/grafana/build_dashboards.py          # or: make dashboards

Every PromQL expression must only use metric names defined in src/docthread/observability/metrics.py;
tests/deploy/test_dashboards.py checks that.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "deploy" / "grafana" / "dashboards"
CHART_FILES = ROOT / "deploy" / "helm" / "docthread" / "files"
ALERTS = ROOT / "deploy" / "prometheus" / "rules" / "docthread-alerts.yaml"
DS = {"type": "prometheus", "uid": "${datasource}"}


class Board:
    """Tiny builder: panels flow left to right in a 24-column grid."""

    def __init__(self, uid: str, title: str, description: str, tags: list[str]) -> None:
        self.uid, self.title, self.description, self.tags = uid, title, description, tags
        self.panels: list[dict[str, Any]] = []
        self.x = self.y = self.row_h = 0

    def _place(self, w: int, h: int) -> dict[str, int]:
        if self.x + w > 24:
            self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        pos = {"x": self.x, "y": self.y, "w": w, "h": h}
        self.x += w
        self.row_h = max(self.row_h, h)
        return pos

    def row(self, title: str) -> None:
        if self.x:
            self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        self.panels.append({"type": "row", "title": title, "collapsed": False, "id": len(self.panels) + 1,
                            "gridPos": {"x": 0, "y": self.y, "w": 24, "h": 1}, "panels": []})
        self.y += 1

    def panel(self, kind: str, title: str, desc: str, targets: list[tuple[str, str]], *, w: int = 12, h: int = 8,
              unit: str = "short", thresholds: list[tuple[str, float | None]] | None = None,
              extra: dict[str, Any] | None = None) -> None:
        steps = [{"color": c, "value": v} for c, v in (thresholds or [("green", None)])]
        p: dict[str, Any] = {
            "id": len(self.panels) + 1, "type": kind, "title": title, "description": desc, "datasource": DS,
            "gridPos": self._place(w, h),
            "fieldConfig": {"defaults": {"unit": unit, "thresholds": {"mode": "absolute", "steps": steps}},
                            "overrides": []},
            "options": {"legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                        "tooltip": {"mode": "multi", "sort": "desc"}},
            "targets": [{"refId": chr(65 + i), "datasource": DS, "expr": expr, "legendFormat": legend}
                        for i, (expr, legend) in enumerate(targets)],
        }
        if kind == "stat":
            p["options"] = {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                            "colorMode": "value", "graphMode": "area", "textMode": "auto"}
        p.update(extra or {})
        self.panels.append(p)

    def stat(self, title: str, desc: str, expr: str, **kw: Any) -> None:
        self.panel("stat", title, desc, [(expr, title)], w=kw.pop("w", 6), h=kw.pop("h", 5), **kw)

    def ts(self, title: str, desc: str, targets: list[tuple[str, str]], **kw: Any) -> None:
        self.panel("timeseries", title, desc, targets, **kw)

    def json(self) -> dict[str, Any]:
        return {
            "uid": self.uid, "title": self.title, "description": self.description, "tags": ["docthread", *self.tags],
            "schemaVersion": 39, "version": 1, "editable": True, "graphTooltip": 1, "refresh": "30s",
            "time": {"from": "now-6h", "to": "now"}, "timezone": "browser",
            "templating": {"list": [
                {"name": "datasource", "label": "Data source", "type": "datasource", "query": "prometheus",
                 "current": {}, "hide": 0},
            ]},
            "annotations": {"list": []}, "links": [], "panels": self.panels,
        }


def q(metric: str, by: str, window: str = "5m", quantile: float = 0.95) -> str:
    return f"histogram_quantile({quantile}, sum by (le{', ' + by if by else ''}) (rate({metric}_bucket[{window}])))"


def overview() -> Board:
    b = Board("docthread-overview", "DocThread AI Overview", "Traffic, latency, errors and answer outcomes.", ["overview"])
    b.row("Golden signals")
    b.stat("Requests / s", "All HTTP requests per second.", "sum(rate(docthread_http_requests_total[5m]))", unit="reqps")
    b.stat("p95 latency", "95% of HTTP requests finish faster than this.",
           q("docthread_http_request_duration_seconds", ""), unit="s",
           thresholds=[("green", None), ("orange", 2), ("red", 4)])
    b.stat("5xx error rate", "Share of requests that failed on the server side. SLO: under 2%.",
           'sum(rate(docthread_http_requests_total{status=~"5.."}[5m])) / clamp_min(sum(rate(docthread_http_requests_total[5m])), 1e-9)',
           unit="percentunit", thresholds=[("green", None), ("orange", 0.01), ("red", 0.02)])
    b.stat("Refusal rate", "Share of answers that said 'I don't know' (outcome refused).",
           'sum(rate(docthread_answers_total{outcome="refused"}[15m])) / clamp_min(sum(rate(docthread_answers_total[15m])), 1e-9)',
           unit="percentunit", thresholds=[("green", None), ("orange", 0.2), ("red", 0.4)])
    b.row("Traffic and latency")
    b.ts("Requests by route", "Requests per second split by API route and status.",
         [("sum by (route, status) (rate(docthread_http_requests_total[5m]))", "{{route}} {{status}}")], unit="reqps")
    b.ts("Latency p50 / p95 by route", "Median and tail latency per route.",
         [(q("docthread_http_request_duration_seconds", "route", quantile=0.5), "p50 {{route}}"),
          (q("docthread_http_request_duration_seconds", "route"), "p95 {{route}}")], unit="s")
    b.ts("Ask latency p95 by pipeline route", "End-to-end question latency: documents, sql, web, chat, calculator.",
         [(q("docthread_ask_duration_seconds", "route"), "{{route}}")], unit="s")
    b.ts("Pipeline stage latency p95", "Where the time goes: retrieve, rerank, generate, guard and so on.",
         [(q("docthread_stage_duration_seconds", "stage"), "{{stage}}")], unit="s")
    b.row("Answers")
    b.ts("Answers by outcome", "grounded, ungrounded, refused or cached (from the ask pipeline).",
         [("sum by (outcome) (rate(docthread_answers_total[5m]))", "{{outcome}}")], unit="ops")
    b.ts("Limits and auth failures", "Requests refused by rate limits or budgets, and failed logins.",
         [("sum by (kind) (rate(docthread_rate_limited_total[5m]))", "limited {{kind}}"),
          ("sum by (reason) (rate(docthread_auth_failures_total[5m]))", "auth {{reason}}")], unit="ops")
    return b


def llm_cost() -> Board:
    b = Board("docthread-llm-cost", "LLM Usage and Cost", "Tokens, spend, fallbacks, circuit breakers and cache.",
              ["llm", "cost"])
    b.row("Spend")
    b.stat("Cost last 24h (USD)", "Total LLM spend in the last day.", "sum(increase(docthread_llm_cost_usd_total[24h]))",
           unit="currencyUSD")
    b.stat("Tokens last 24h", "Prompt plus completion tokens.", "sum(increase(docthread_llm_tokens_total[24h]))")
    b.stat("Cache hit rate", "Share of questions answered from the answer cache (no LLM call).",
           'sum(rate(docthread_cache_requests_total{result="hit"}[1h])) / clamp_min(sum(rate(docthread_cache_requests_total[1h])), 1e-9)',
           unit="percentunit")
    b.stat("Open circuits", "Models whose circuit breaker is open (calls are skipped).",
           "count(docthread_circuit_state == 2) or vector(0)", thresholds=[("green", None), ("red", 1)])
    b.row("Tokens and cost")
    b.ts("Tokens by model", "Tokens per second by model and kind (prompt or completion).",
         [("sum by (model, kind) (rate(docthread_llm_tokens_total[5m]))", "{{model}} {{kind}}")])
    b.ts("Tokens by tenant (1h)", "Which tenants use the most tokens.",
         [("topk(10, sum by (tenant) (increase(docthread_llm_tokens_total[1h])))", "{{tenant}}")])
    b.ts("Cost per day by tenant", "Daily spend per tenant; compare with DOCTHREAD_TENANT_DAILY_COST_USD.",
         [("sum by (tenant) (increase(docthread_llm_cost_usd_total[1d]))", "{{tenant}}")], unit="currencyUSD")
    b.ts("Projected daily cost (burn rate)", "Spend of the last hour times 24. Above the budget means trouble.",
         [("sum by (tenant) (rate(docthread_llm_cost_usd_total[1h])) * 86400", "{{tenant}}")], unit="currencyUSD")
    b.row("Reliability")
    b.ts("LLM calls by status", "Successful and failed provider calls.",
         [("sum by (model, status) (rate(docthread_llm_requests_total[5m]))", "{{model}} {{status}}")], unit="ops")
    b.ts("Fallbacks", "Times a request moved to the next model in the chain.",
         [("sum by (from_model, to_model) (increase(docthread_llm_fallbacks_total[15m]))", "{{from_model}} -> {{to_model}}")])
    b.ts("Circuit state", "0 closed (healthy), 1 half-open (testing), 2 open (skipped).",
         [("max by (model) (docthread_circuit_state)", "{{model}}")], extra={"interval": "30s"})
    b.ts("Cache lookups", "Hits and misses of the answer cache.",
         [("sum by (result) (rate(docthread_cache_requests_total[5m]))", "{{result}}")], unit="ops")
    return b


def quality() -> Board:
    b = Board("docthread-quality-safety", "AI Quality and Safety",
              "Grounding, retrieval quality, user feedback, guardrails, eval scores and PII.", ["quality", "safety"])
    b.row("Quality now")
    b.stat("Grounding median", "Median share of the answer backed by retrieved text. Alert below 0.5.",
           q("docthread_grounding_score", "", "30m", 0.5), unit="percentunit",
           thresholds=[("red", None), ("orange", 0.5), ("green", 0.7)])
    b.stat("Thumbs down ratio (24h)", "Share of feedback that is negative. Alert above 30%.",
           'sum(increase(docthread_feedback_total{rating="down"}[24h])) / clamp_min(sum(increase(docthread_feedback_total[24h])), 1)',
           unit="percentunit", thresholds=[("green", None), ("orange", 0.2), ("red", 0.3)])
    b.stat("Eval hit rate", "Latest offline evaluation hit rate (docthread eval).", 'max(docthread_eval_score{metric="hit_rate"})',
           unit="percentunit", thresholds=[("red", None), ("green", 0.8)])
    b.stat("Eval faithfulness", "Latest offline evaluation faithfulness.", 'max(docthread_eval_score{metric="faithfulness"})',
           unit="percentunit", thresholds=[("red", None), ("green", 0.7)])
    b.row("Answers and retrieval")
    b.panel("heatmap", "Grounding score distribution", "How grounded answers are over time (darker = more answers).",
            [("sum by (le) (increase(docthread_grounding_score_bucket[10m]))", "{{le}}")],
            extra={"options": {"calculate": False, "yAxis": {"unit": "percentunit"}}})
    b.ts("Retrieval top score p50 / p10", "Best reranked score per question; a drop means retrieval got worse.",
         [(q("docthread_retrieval_top_score", "", "15m", 0.5), "p50"), (q("docthread_retrieval_top_score", "", "15m", 0.1), "p10")],
         unit="percentunit")
    b.ts("Chunks passed to generation (avg)", "Average number of chunks in the prompt.",
         [("sum(rate(docthread_retrieval_chunks_sum[15m])) / clamp_min(sum(rate(docthread_retrieval_chunks_count[15m])), 1e-9)",
           "avg chunks")])
    b.ts("Feedback up vs down", "User thumbs up and down per hour.",
         [("sum by (rating) (increase(docthread_feedback_total[1h]))", "{{rating}}")])
    b.row("Safety")
    b.ts("Guardrail events by category and action", "prompt_injection, jailbreak, pii, toxicity... blocked or redacted.",
         [("sum by (category, action) (rate(docthread_guardrail_events_total[5m]))", "{{category}} {{action}}")], unit="ops")
    b.ts("Guardrail events by stage", "input, retrieved (indirect injection) or output.",
         [("sum by (stage) (rate(docthread_guardrail_events_total[5m]))", "{{stage}}")], unit="ops")
    b.ts("PII detections at ingestion", "PII found in uploaded documents by type and what DocThread did.",
         [("sum by (type, action) (increase(docthread_pii_detections_total[1h]))", "{{type}} {{action}}")])
    b.ts("Eval scores", "Every metric of the latest evaluation run.",
         [("max by (metric) (docthread_eval_score)", "{{metric}}")], unit="percentunit")
    return b


def ingestion() -> Board:
    b = Board("docthread-ingestion", "Ingestion", "Document jobs, queue health and chunks written.", ["ingestion"])
    b.row("Queue")
    b.stat("Queue depth", "Jobs waiting for a worker.", "max(docthread_queue_depth)",
           thresholds=[("green", None), ("orange", 50), ("red", 200)])
    b.stat("Oldest job age", "Age of the oldest waiting job. Alert above 10 minutes.",
           "max(docthread_queue_oldest_job_age_seconds)", unit="s", thresholds=[("green", None), ("orange", 300), ("red", 600)])
    b.stat("Failed jobs (24h)", "Ingestion jobs that failed after retries.",
           'sum(increase(docthread_ingest_jobs_total{status="failed"}[24h]))', thresholds=[("green", None), ("red", 1)])
    b.stat("Indexed sources", "Sources indexed across tenants.", "sum(docthread_documents)")
    b.row("Throughput")
    b.ts("Jobs by status", "queued, running, succeeded, failed.",
         [("sum by (status) (increase(docthread_ingest_jobs_total[15m]))", "{{status}}")])
    b.ts("Queue depth and age", "Depth (left) and oldest age (seconds).",
         [("max(docthread_queue_depth)", "depth"), ("max(docthread_queue_oldest_job_age_seconds)", "oldest age s")])
    b.ts("Chunks written / s", "Chunks written to the vector store and BM25.",
         [("sum(rate(docthread_ingest_chunks_total[5m]))", "chunks/s")])
    b.ts("Sources by tenant", "Indexed sources per tenant.", [("sum by (tenant) (docthread_documents)", "{{tenant}}")])
    b.ts("PII found by type", "PII detections while ingesting.",
         [("sum by (type) (increase(docthread_pii_detections_total[1h]))", "{{type}}")], w=24)
    return b


BOARDS = {"docthread-overview.json": overview, "docthread-llm-cost.json": llm_cost,
          "docthread-quality-safety.json": quality, "docthread-ingestion.json": ingestion}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (CHART_FILES / "dashboards").mkdir(parents=True, exist_ok=True)
    for name, build in BOARDS.items():
        body = json.dumps(build().json(), indent=2) + "\n"
        (OUT / name).write_text(body, encoding="utf-8")
        (CHART_FILES / "dashboards" / name).write_text(body, encoding="utf-8")
    shutil.copyfile(ALERTS, CHART_FILES / "docthread-alerts.yaml")
    print(f"wrote {len(BOARDS)} dashboards to {OUT} and {CHART_FILES}")


if __name__ == "__main__":
    main()
