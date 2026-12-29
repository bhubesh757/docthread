"""Evaluation (course branch 12): golden datasets, retrieval and answer metrics, LLM judge, quality gate.

Entry points: `run_eval(c, dataset="golden", k=5)` and `python -m docthread.evaluation.gate`
(the gate is not imported here so `python -m` runs it cleanly).
"""

from docthread.evaluation.dataset import EvalItem, load_dataset, load_thresholds
from docthread.evaluation.runner import list_runs, run_eval

__all__ = ["EvalItem", "list_runs", "load_dataset", "load_thresholds", "run_eval"]
