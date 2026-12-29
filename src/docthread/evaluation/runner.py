"""run_eval: ask every golden question through the real pipeline and score retrieval and answers.

Uses only the public parts of the container: c.ingestor (to seed an isolated "eval" tenant),
c.retriever.retrieve, c.pipeline.ask, c.store.get (to read cited chunks), c.llm (judge).
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from docthread.core.errors import DocThreadError, GuardrailBlocked
from docthread.core.models import Answer, Principal
from docthread.evaluation import metrics as m
from docthread.evaluation.dataset import SAMPLE_DOCS, EvalItem, load_dataset, source_groups
from docthread.evaluation.judge import judge_correctness
from docthread.evaluation.report import render_markdown

EVAL_TENANT = "eval"
SEED_PRINCIPAL = Principal(user_id="eval-seeder", tenant_id=EVAL_TENANT, role="admin",
                           groups=["public", "field-crew"])
SUMMARY_KEYS = ("hit_rate", "recall", "precision", "mrr", "ndcg", "faithfulness", "answer_relevance",
                "correctness", "refusal_accuracy", "false_refusal_rate")


def _name(source: str) -> str:
    return Path(source).name


# --------------------------------------------------------------------------- corpus


def corpus_present(c: Any, tenant_id: str = EVAL_TENANT) -> bool:
    return next(iter(c.store.iter_chunks(tenant_id)), None) is not None


def ensure_eval_corpus(c: Any, docs_dir: Path = SAMPLE_DOCS, tenant_id: str = EVAL_TENANT) -> dict[str, Any]:
    """Ingest the sample docs into the eval tenant once (the ingestor also skips unchanged files)."""
    if corpus_present(c, tenant_id):
        return {"seeded": False, "files": 0}
    groups_by_file = source_groups()
    principal = SEED_PRINCIPAL.model_copy(update={"tenant_id": tenant_id})
    files = sorted(p for p in docs_dir.iterdir() if p.is_file() and not p.name.startswith("."))
    for f in files:
        c.ingestor.ingest_path(str(f), principal, groups=groups_by_file.get(f.name, ["public"]))
    return {"seeded": True, "files": len(files)}


# --------------------------------------------------------------------------- one question


def _retrieved_sources(c: Any, item: EvalItem, principal: Principal, k: int) -> list[str]:
    flt = c.search_filter(principal)
    result = c.retriever.retrieve(item.question, flt, k=k)
    chunks = getattr(result, "chunks", result)
    return m.dedupe(_name(sc.chunk.source) for sc in chunks)


def _cited_texts(c: Any, answer: Answer, tenant_id: str) -> list[str]:
    ids = [cit.chunk_id for cit in answer.citations]
    texts: dict[str, str] = {}
    if ids:
        try:
            texts = {ch.id: ch.text for ch in c.store.get(ids, tenant_id)}
        except Exception:  # noqa: BLE001 - a store without get() falls back to the quotes
            texts = {}
    return [texts.get(cit.chunk_id) or cit.quote for cit in answer.citations]


def _ask(c: Any, item: EvalItem, principal: Principal, k: int) -> tuple[Answer | None, str | None]:
    try:
        return c.pipeline.ask(item.question, principal, session_id=None, options={"top_k": k}), None
    except GuardrailBlocked as exc:
        blocked = Answer(answer="Blocked by guardrails.", refused=True, route="blocked")
        return blocked, f"blocked: {exc.message}"
    except DocThreadError as exc:
        return None, f"{exc.code}: {exc.message}"


def evaluate_item(c: Any, item: EvalItem, k: int, tenant_id: str = EVAL_TENANT) -> dict[str, Any]:
    principal = Principal(user_id="eval-runner", tenant_id=tenant_id, role="member", groups=item.groups)
    row: dict[str, Any] = {"id": item.id, "question": item.question, "tags": item.tags,
                           "must_refuse": item.must_refuse, "expected_sources": item.expected_sources,
                           "reference_answer": item.reference_answer}
    ranked = _retrieved_sources(c, item, principal, k)
    row["retrieved_sources"] = ranked[:k]
    if not item.must_refuse:
        row.update(m.retrieval_scores(ranked, {_name(s) for s in item.expected_sources}, k))
    started = time.perf_counter()
    answer, error = _ask(c, item, principal, k)
    row["latency_ms"] = round((time.perf_counter() - started) * 1000, 2)
    row["error"] = error
    if answer is None:
        row.update(refused=False, answer="", faithfulness=None, answer_relevance=None, correctness=None)
        return row
    refused = m.is_refusal(answer.answer, answer.refused)
    row.update(answer=answer.answer, refused=refused, route=answer.route, cached=answer.cached,
               grounding_score=answer.grounding_score,
               cited_sources=[_name(x.source) for x in answer.citations],
               prompt_tokens=answer.usage.prompt_tokens, completion_tokens=answer.usage.completion_tokens,
               cost_usd=answer.usage.cost_usd)
    if refused:
        row.update(faithfulness=None, answer_relevance=None,
                   correctness=None if item.must_refuse else 0.0)
        return row
    row["faithfulness"] = m.faithfulness(answer.answer, _cited_texts(c, answer, tenant_id))
    row["answer_relevance"] = round(m.answer_relevance(item.question, answer.answer), 4)
    if item.must_refuse or not item.reference_answer:
        row["correctness"] = 0.0 if item.must_refuse else None
    else:
        verdict = judge_correctness(c, item.question, m.strip_citations(answer.answer), item.reference_answer)
        row["correctness"], row["judge_reason"] = verdict["score"], verdict["reason"]
    return row


# --------------------------------------------------------------------------- aggregate


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    answerable = [r for r in rows if not r["must_refuse"]]
    outcomes = [(r["must_refuse"], bool(r.get("refused"))) for r in rows if r.get("error") is None
                or str(r.get("error", "")).startswith("blocked")]
    summary: dict[str, Any] = {k: m.mean(r.get(k) for r in answerable)
                               for k in ("hit_rate", "recall", "precision", "mrr", "ndcg")}
    summary["faithfulness"] = m.mean(r.get("faithfulness") for r in rows)
    summary["answer_relevance"] = m.mean(r.get("answer_relevance") for r in rows)
    summary["correctness"] = m.mean(r.get("correctness") for r in answerable)
    ra, fr = m.refusal_accuracy(outcomes), m.false_refusal_rate(outcomes)
    summary["refusal_accuracy"] = round(ra, 4) if ra is not None else None
    summary["false_refusal_rate"] = round(fr, 4) if fr is not None else None
    lat = [float(r["latency_ms"]) for r in rows if "latency_ms" in r]
    errors = sum(1 for r in rows if r.get("error") and not str(r["error"]).startswith("blocked"))
    tokens = sum(int(r.get("prompt_tokens", 0)) + int(r.get("completion_tokens", 0)) for r in rows)
    summary.update(latency_p50_ms=m.percentile(lat, 50), latency_p95_ms=m.percentile(lat, 95), errors=errors,
                   questions=len(rows), answerable=len(answerable), unanswerable=len(rows) - len(answerable),
                   tokens=tokens, cost_usd=round(sum(float(r.get("cost_usd", 0.0)) for r in rows), 6))
    return summary


def by_tag(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        for t in r.get("tags") or ["untagged"]:
            groups[t].append(r)
    out = {}
    for tag, rs in sorted(groups.items()):
        out[tag] = {"questions": len(rs), "hit_rate": m.mean(r.get("hit_rate") for r in rs),
                    "faithfulness": m.mean(r.get("faithfulness") for r in rs),
                    "refused": sum(1 for r in rs if r.get("refused"))}
    return out


def set_gauges(summary: dict[str, Any]) -> None:
    from docthread.observability.metrics import EVAL_SCORE

    for key in SUMMARY_KEYS:
        if summary.get(key) is not None:
            EVAL_SCORE.labels(key).set(float(summary[key]))


# --------------------------------------------------------------------------- reports


def reports_dir(c: Any) -> Path:
    return Path(getattr(c.settings, "data_dir", "./.docthread")) / "eval"


def write_report(report: dict[str, Any], directory: Path) -> dict[str, str]:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = report["run_id"]
    json_path = directory / f"report-{stamp}.json"
    md_path = directory / f"report-{stamp}.md"
    body = json.dumps(report, indent=2, default=str)
    json_path.write_text(body, encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    (directory / "latest.json").write_text(body, encoding="utf-8")
    (directory / "latest.md").write_text(render_markdown(report), encoding="utf-8")
    return {"json": str(json_path), "markdown": str(md_path)}


def list_runs(c: Any, limit: int = 20) -> list[dict[str, Any]]:
    """Past reports, newest first (for GET /v1/eval/runs)."""
    out = []
    for p in sorted(reports_dir(c).glob("report-*.json"), reverse=True)[:limit]:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        out.append({"run_id": data.get("run_id"), "dataset": data.get("dataset"),
                    "created_at": data.get("created_at"), "summary": data.get("summary", {})})
    return out


def run_eval(c: Any, dataset: str = "golden", k: int = 5, *, items: list[EvalItem] | None = None,
             write: bool = True, tenant_id: str = EVAL_TENANT) -> dict[str, Any]:
    """Seed the eval tenant if needed, run every question, score, write JSON + markdown, set gauges."""
    seed = ensure_eval_corpus(c, tenant_id=tenant_id)
    questions = items if items is not None else load_dataset(dataset)
    now = datetime.now(UTC)
    rows = [evaluate_item(c, it, k, tenant_id) for it in questions]
    report: dict[str, Any] = {
        "run_id": now.strftime("%Y%m%dT%H%M%S%fZ"), "created_at": now.isoformat(), "dataset": dataset, "k": k,
        "mode": getattr(c.settings, "mode", "unknown"), "llm": getattr(c.llm, "name", "unknown"),
        "seed": seed, "summary": summarize(rows), "by_tag": by_tag(rows), "items": rows,
    }
    set_gauges(report["summary"])
    if write:
        report["paths"] = write_report(report, reports_dir(c))
    return report
