"""Quality gate: run the eval (or read a saved report) and exit non-zero when a score is below its threshold.

    python -m docthread.evaluation.gate --min-hit-rate 0.8 --min-faithfulness 0.7 --min-refusal 0.8

Defaults come from data/eval/thresholds.yaml; flags override them. Exit codes: 0 pass, 1 below threshold,
2 the eval itself could not run.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from docthread.evaluation.dataset import load_thresholds
from docthread.evaluation.report import render_markdown

# threshold name -> (summary key, direction)
CHECKS: dict[str, tuple[str, str]] = {
    "min_hit_rate": ("hit_rate", "min"),
    "min_recall": ("recall", "min"),
    "min_mrr": ("mrr", "min"),
    "min_ndcg": ("ndcg", "min"),
    "min_faithfulness": ("faithfulness", "min"),
    "min_relevance": ("answer_relevance", "min"),
    "min_correctness": ("correctness", "min"),
    "min_refusal": ("refusal_accuracy", "min"),
    "max_false_refusal": ("false_refusal_rate", "max"),
    "max_errors": ("errors", "max"),
}


def check_gate(summary: dict[str, Any], thresholds: dict[str, Any]) -> list[str]:
    """Human-readable failures; empty means the gate passes. A missing score fails a `min_` check."""
    failures = []
    for name, limit in thresholds.items():
        if limit is None or name not in CHECKS:
            continue
        key, direction = CHECKS[name]
        value = summary.get(key)
        if direction == "min" and (value is None or float(value) < float(limit)):
            failures.append(f"{key} = {value} is below {limit}")
        elif direction == "max" and value is not None and float(value) > float(limit):
            failures.append(f"{key} = {value} is above {limit}")
    return failures


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m docthread.evaluation.gate", description=__doc__.splitlines()[0])
    p.add_argument("--dataset", default="golden")
    p.add_argument("--k", type=int, default=5)
    p.add_argument("--report", type=Path, help="gate an existing JSON report instead of running the eval")
    p.add_argument("--thresholds", type=Path, help="YAML file (default data/eval/thresholds.yaml)")
    p.add_argument("--markdown", type=Path, help="also write the markdown summary here")
    for name in CHECKS:
        p.add_argument("--" + name.replace("_", "-"), type=float, dest=name, default=None)
    return p


def resolve_thresholds(args: argparse.Namespace) -> dict[str, Any]:
    thresholds = load_thresholds(args.thresholds)
    for name in CHECKS:
        if getattr(args, name) is not None:
            thresholds[name] = getattr(args, name)
    return thresholds


def _run(args: argparse.Namespace) -> dict[str, Any]:
    if args.report:
        return json.loads(args.report.read_text(encoding="utf-8"))
    from docthread.container import DocThread
    from docthread.evaluation.runner import run_eval

    return run_eval(DocThread(), dataset=args.dataset, k=args.k)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    thresholds = resolve_thresholds(args)
    try:
        report = _run(args)
    except Exception as exc:  # noqa: BLE001 - any crash is a gate error, reported plainly
        print(f"eval gate: could not run the evaluation: {exc}", file=sys.stderr)
        return 2
    failures = check_gate(report.get("summary", {}), thresholds)
    md = render_markdown(report, failures)
    print(md)
    if args.markdown:
        args.markdown.write_text(md, encoding="utf-8")
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as fh:
            fh.write(md)
    print("eval gate:", "FAIL" if failures else "PASS", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
