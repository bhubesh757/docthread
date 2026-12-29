from __future__ import annotations

import json

from docthread.evaluation.gate import check_gate, main

GOOD = {"hit_rate": 0.9, "mrr": 0.7, "faithfulness": 0.8, "refusal_accuracy": 1.0, "false_refusal_rate": 0.1,
        "errors": 0}


def test_check_gate_pass_and_fail():
    t = {"min_hit_rate": 0.8, "min_faithfulness": 0.7, "min_refusal": 0.8, "max_false_refusal": 0.2}
    assert check_gate(GOOD, t) == []
    bad = dict(GOOD, hit_rate=0.5, false_refusal_rate=0.5)
    fails = check_gate(bad, t)
    assert len(fails) == 2 and "hit_rate" in fails[0]


def test_missing_score_fails_min_check_but_not_max():
    assert check_gate({}, {"min_faithfulness": 0.7}) == ["faithfulness = None is below 0.7"]
    assert check_gate({}, {"max_false_refusal": 0.2}) == []
    assert check_gate(GOOD, {"unknown_key": 1, "min_hit_rate": None}) == []


def test_main_on_saved_report(tmp_path, monkeypatch):
    summary_file = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))
    report = tmp_path / "r.json"
    report.write_text(json.dumps({"run_id": "1", "summary": GOOD, "items": []}))
    md = tmp_path / "out.md"
    assert main(["--report", str(report), "--markdown", str(md)]) == 0
    assert "PASS" in md.read_text() and "PASS" in summary_file.read_text()
    assert main(["--report", str(report), "--min-hit-rate", "0.95"]) == 1


def test_main_returns_2_when_eval_cannot_run(tmp_path):
    assert main(["--report", str(tmp_path / "missing.json")]) == 2
