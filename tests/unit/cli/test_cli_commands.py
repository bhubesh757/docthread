"""The `docthread` command line."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from docthread.cli import build_parser, gate_failures

ROOT = Path(__file__).resolve().parents[3]


def test_parser_has_every_command():
    sub = next(a for a in build_parser()._actions if a.dest == "command")
    assert set(sub.choices) >= {
        "serve",
        "worker",
        "scheduler",
        "ingest",
        "ask",
        "search",
        "eval",
        "seed-demo",
        "create-tenant",
        "create-key",
        "mcp",
        "doctor",
        "version",
    }


def test_version(run):
    code, out = run(["version"])
    assert code == 0 and out.startswith("docthread ")


def test_python_dash_m_works():
    r = subprocess.run(
        [sys.executable, "-m", "docthread", "version"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"},
        timeout=60,
    )
    assert r.returncode == 0 and r.stdout.startswith("docthread ")


def test_ask_json_and_stream(run, stub_container):
    code, out = run(["ask", "What is the late fee?", "--tenant", "t1"], stub_container)
    assert code == 0 and json.loads(out)["citations"][0]["source"] == "billing-policy.md"
    code, out = run(["ask", "What is the late fee?", "--stream", "--tenant", "t1"], stub_container)
    assert code == 0 and "Answer to:" in out and "Sources:" in out


def test_search_uses_operator_tenant(run, stub_container):
    code, out = run(["search", "anything", "--tenant", "t2"], stub_container)
    assert code == 0
    assert {r["source"] for r in json.loads(out)["results"]} == {"other-tenant.md"}


def test_ingest_directory(run, stub_container, tmp_path):
    stub_container.ingestor.ingest_path = lambda path, p, groups=None: [  # type: ignore[method-assign]
        stub_container.ingestor.ingest_bytes(b"x", "a.md", p, groups)
    ]
    code, out = run(["ingest", str(tmp_path), "--groups", "field-crew"], stub_container)
    assert code == 0 and json.loads(out)[0]["source"] == "a.md"


def test_create_tenant_and_key_with_real_auth(run, real_container):
    code, out = run(
        ["create-tenant", "Northwind Grid", "--admin-email", "it@northwind.example", "--id", "t_nw"],
        real_container,
    )
    assert code == 0
    body = json.loads(out)
    assert body["tenant"]["id"] == "t_nw" and body["owner_api_key"].startswith("sk_live_")
    code, out = run(
        ["create-key", "--tenant", "t_nw", "--name", "ci-bot", "--role", "member"], real_container
    )
    assert code == 0
    key = json.loads(out)["key"]
    p = real_container.auth.authenticate(None, key)
    assert p.tenant_id == "t_nw" and p.role == "member"


def test_create_key_for_missing_tenant_fails(run, real_container):
    with pytest.raises(SystemExit):
        run(["create-key", "--tenant", "nope", "--name", "x"], real_container)


def test_doctor_in_test_mode(run, real_container):
    code, out = run(["doctor"], real_container)
    assert code == 0, out
    assert "[ok] database" in out and "[ok] vector store" in out
    assert "change-me" not in out


def test_gate_failures():
    summary = {"hit_rate": 0.9, "faithfulness": 0.6, "refusal_accuracy": 0.5, "false_refusal_rate": 0.5}
    th = {
        "min_hit_rate": 0.8,
        "min_faithfulness": 0.7,
        "min_refusal": 0.8,
        "max_false_refusal": 0.4,
        "min_mrr": 0.5,
    }
    failures = gate_failures(summary, th)
    assert len(failures) == 3
    assert any("faithfulness" in f for f in failures) and not any("hit_rate" in f for f in failures)


def test_eval_gate_exit_code(run, stub_container, monkeypatch):
    from docthread.evaluation import dataset, runner

    monkeypatch.setattr(runner, "run_eval", lambda c, d, k: {"run_id": "r", "summary": {"hit_rate": 0.1}})
    monkeypatch.setattr(dataset, "load_thresholds", lambda: {"min_hit_rate": 0.8})
    code, out = run(["eval", "--gate"], stub_container)
    assert code == 1 and "GATE FAIL" in out
    code, out = run(["eval"], stub_container)
    assert code == 0


def test_seed_demo_with_real_components(run, real_container, tmp_path):
    pytest.importorskip("docthread.ingestion.pipeline")
    code, out = run(["seed-demo", "--docs", str(ROOT / "data/sample/docs")], real_container)
    assert code == 0, out
    assert "Owner API key" in out and "field-crew-safety.md" in out
    sources = {d["source"]: d for d in real_container.store.list_sources("default", None)}
    assert sources["field-crew-safety.md"]["groups"] == ["field-crew"]
    assert "billing-policy.md" in sources
    code, out2 = run(["seed-demo", "--docs", str(ROOT / "data/sample/docs")], real_container)
    assert code == 0 and "Owner API key" not in out2 and "(unchanged)" in out2


def test_docthread_error_is_reported_not_raised(run, stub_container, monkeypatch):
    from docthread.core.errors import BudgetExceeded

    def over(*a, **k):
        raise BudgetExceeded("daily budget spent")

    monkeypatch.setattr(stub_container.pipeline, "ask", over)
    code, out = run(["ask", "hi"], stub_container)
    assert code == 1 and "budget_exceeded" in out


def test_worker_flags_are_passed_through(run, monkeypatch):
    from docthread.workers import worker

    seen = {}
    monkeypatch.setattr(worker, "main", lambda argv: seen.setdefault("argv", argv) and 0)
    code, _ = run(["worker", "--once"])
    assert code == 0 and seen["argv"] == ["--once"]
    with pytest.raises(SystemExit):
        run(["version", "--bogus"])
