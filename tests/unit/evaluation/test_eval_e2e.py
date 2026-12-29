"""End-to-end eval on the real container in mock mode. Skips until the pipeline modules exist."""

from __future__ import annotations

import importlib.util

import pytest

from docthread.evaluation.gate import check_gate

MODULES = ("docthread.ingestion.pipeline", "docthread.retrieval.hybrid", "docthread.agents.graph")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(any(importlib.util.find_spec(m) is None for m in MODULES),
                       reason="pipeline modules not built yet"),
]


def test_golden_eval_passes_gate_in_mock_mode(tmp_path):
    from docthread.config import Settings
    from docthread.container import DocThread
    from docthread.evaluation.runner import run_eval

    c = DocThread(Settings(env="test", mode="mock", data_dir=str(tmp_path), database_url="sqlite:///:memory:",
                       vector_store="memory"))
    report = run_eval(c, "golden", k=5)
    assert report["summary"]["errors"] == 0
    gate = {"min_hit_rate": 0.8, "min_faithfulness": 0.7, "min_refusal": 0.8}
    assert check_gate(report["summary"], gate) == [], report["summary"]
