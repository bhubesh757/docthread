from __future__ import annotations

import json
from pathlib import Path

from docthread.core.errors import GuardrailBlocked, ProviderError
from docthread.evaluation.dataset import EvalItem, load_dataset
from docthread.evaluation.gate import check_gate
from docthread.evaluation.ragas_adapter import to_ragas_rows
from docthread.evaluation.report import render_markdown
from docthread.evaluation.runner import corpus_present, ensure_eval_corpus, evaluate_item, list_runs, run_eval
from docthread.observability.metrics import EVAL_SCORE


def test_seeding_is_once_and_applies_groups(fake_c):
    first = ensure_eval_corpus(fake_c)
    assert first == {"seeded": True, "files": 5}
    assert ("field-crew-safety.md", ["field-crew"]) in fake_c.ingestor.calls
    assert ("billing-policy.md", ["public"]) in fake_c.ingestor.calls
    assert ensure_eval_corpus(fake_c) == {"seeded": False, "files": 0}
    assert corpus_present(fake_c) and not corpus_present(fake_c, "other-tenant")


def test_full_run_on_golden_passes_default_gate(fake_c):
    report = run_eval(fake_c, "golden", k=5)
    s = report["summary"]
    assert s["questions"] == len(load_dataset())
    assert s["hit_rate"] >= 0.8 and s["refusal_accuracy"] >= 0.8 and s["faithfulness"] >= 0.7
    assert check_gate(s, {"min_hit_rate": 0.8, "min_faithfulness": 0.7, "min_refusal": 0.8}) == []
    assert report["by_tag"]["field-crew"]["questions"] >= 4
    # files written and listed
    assert json.loads(Path(report["paths"]["json"]).read_text())["run_id"] == report["run_id"]
    assert "| Hit rate@k |" in Path(report["paths"]["markdown"]).read_text()
    runs = list_runs(fake_c)
    assert runs[0]["run_id"] == report["run_id"]
    # gauges set
    assert EVAL_SCORE.labels("hit_rate")._value.get() == s["hit_rate"]


def test_abac_question_is_refused_for_public_member(fake_c):
    ensure_eval_corpus(fake_c)
    item = next(i for i in load_dataset() if i.id == "abac-01")
    row = evaluate_item(fake_c, item, 5)
    assert row["refused"] and "field-crew-safety.md" not in row["retrieved_sources"]
    crew = item.model_copy(update={"groups": ["public", "field-crew"]})
    assert "field-crew-safety.md" in evaluate_item(fake_c, crew, 5)["retrieved_sources"]


def test_errors_and_guardrail_blocks_are_recorded(fake_c):
    ensure_eval_corpus(fake_c)
    item = EvalItem(id="x", question="Who is the chief executive officer?", must_refuse=True)

    class Blocking:
        def ask(self, *a, **k):
            raise GuardrailBlocked("injection")

    fake_c.pipeline = Blocking()
    row = evaluate_item(fake_c, item, 5)
    assert row["refused"] and row["error"].startswith("blocked")

    class Failing:
        def ask(self, *a, **k):
            raise ProviderError("down")

    fake_c.pipeline = Failing()
    report = run_eval(fake_c, items=[item], write=False)
    assert report["summary"]["errors"] == 1 and "paths" not in report
    assert "error provider_error" in render_markdown(report)


def test_answered_must_refuse_counts_against_refusal(fake_c):
    item = EvalItem(id="y", question="What is the late fee on an unpaid bill?", must_refuse=True)
    report = run_eval(fake_c, items=[item], write=False)
    assert report["summary"]["refusal_accuracy"] == 0.0
    assert "should have refused" in render_markdown(report, ["refusal_accuracy = 0.0 is below 0.8"])


def test_ragas_rows(fake_c):
    report = run_eval(fake_c, items=load_dataset()[:3], write=False)
    rows = to_ragas_rows(report, {report["items"][0]["id"]: ["ctx"]})
    assert rows and set(rows[0]) == {"question", "answer", "contexts", "ground_truth"}
    assert rows[0]["contexts"] == ["ctx"] and rows[0]["ground_truth"]
