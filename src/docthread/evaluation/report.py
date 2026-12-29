"""Markdown rendering of an eval report (written next to the JSON, shown in CI job summaries)."""

from __future__ import annotations

from typing import Any

ROWS = (
    ("hit_rate", "Hit rate@k"), ("recall", "Recall@k"), ("precision", "Precision@k"), ("mrr", "MRR"),
    ("ndcg", "nDCG@k"), ("faithfulness", "Faithfulness"), ("answer_relevance", "Answer relevance"),
    ("correctness", "Correctness (judge)"), ("refusal_accuracy", "Refusal accuracy"),
    ("false_refusal_rate", "False refusal rate"),
)


def _fmt(v: Any) -> str:
    if v is None:
        return "n/a"
    if isinstance(v, float):
        return f"{v:.3f}"
    return str(v)


def render_markdown(report: dict[str, Any], failures: list[str] | None = None) -> str:
    s = report.get("summary", {})
    lines = [
        f"# DocThread evaluation report ({report.get('dataset', '?')})", "",
        f"Run `{report.get('run_id', '')}` at {report.get('created_at', '')}, "
        f"mode `{report.get('mode', '')}`, "
        f"llm `{report.get('llm', '')}`, k = {report.get('k', '')}.", "",
        f"Questions: {s.get('questions', 0)} ({s.get('answerable', 0)} answerable, "
        f"{s.get('unanswerable', 0)} must refuse), errors: {s.get('errors', 0)}, "
        f"p50 {_fmt(s.get('latency_p50_ms'))} ms, p95 {_fmt(s.get('latency_p95_ms'))} ms.", "",
        "| Metric | Score |", "|---|---|",
    ]
    lines += [f"| {label} | {_fmt(s.get(key))} |" for key, label in ROWS]
    if failures is not None:
        lines += ["", "## Gate", ""]
        lines += [f"- FAIL: {f}" for f in failures] or ["- PASS: all thresholds met"]
    tags = report.get("by_tag") or {}
    if tags:
        lines += ["", "## By tag", "", "| Tag | Questions | Hit rate | Faithfulness | Refused |",
                  "|---|---|---|---|---|"]
        lines += [f"| {t} | {v['questions']} | {_fmt(v['hit_rate'])} | {_fmt(v['faithfulness'])} "
                  f"| {v['refused']} |" for t, v in tags.items()]
    misses = [r for r in report.get("items", []) if _is_miss(r)]
    if misses:
        lines += ["", "## Questions to look at", ""]
        lines += [f"- `{r['id']}` {r['question']} -> {_why(r)}" for r in misses[:25]]
    return "\n".join(lines) + "\n"


def _is_miss(r: dict[str, Any]) -> bool:
    if r.get("error") and not str(r["error"]).startswith("blocked"):
        return True
    if r.get("must_refuse"):
        return not r.get("refused")
    return r.get("hit_rate") == 0.0 or bool(r.get("refused")) or (r.get("faithfulness") or 1.0) < 0.5


def _why(r: dict[str, Any]) -> str:
    if r.get("error") and not str(r["error"]).startswith("blocked"):
        return f"error {r['error']}"
    if r.get("must_refuse"):
        return "answered but should have refused"
    if r.get("refused"):
        return "refused an answerable question"
    if r.get("hit_rate") == 0.0:
        return f"expected {r.get('expected_sources')} got {r.get('retrieved_sources')}"
    return f"low faithfulness {_fmt(r.get('faithfulness'))}"
