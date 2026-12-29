"""Optional RAGAS adapter. DocThread's own metrics need nothing extra; RAGAS adds model-based scores.

    pip install ragas datasets
    from docthread.evaluation.ragas_adapter import to_ragas_rows, ragas_evaluate

RAGAS calls a real LLM, so it is never used in tests or in mock mode.
"""

from __future__ import annotations

from typing import Any


def to_ragas_rows(report: dict[str, Any],
                  contexts: dict[str, list[str]] | None = None) -> list[dict[str, Any]]:
    """Convert DocThread eval rows to RAGAS's column names (question, answer, contexts, ground_truth)."""
    contexts = contexts or {}
    rows = []
    for r in report.get("items", []):
        if r.get("must_refuse") or not r.get("answer"):
            continue
        rows.append({"question": r["question"], "answer": r["answer"],
                     "contexts": contexts.get(r["id"], []), "ground_truth": r.get("reference_answer", "")})
    return rows


def ragas_evaluate(rows: list[dict[str, Any]], metric_names: tuple[str, ...] = (
        "faithfulness", "answer_relevancy", "context_precision")) -> dict[str, float]:
    """Run RAGAS on the rows. Raises ImportError with an install hint when ragas is missing."""
    try:
        import ragas
        from datasets import Dataset
    except ImportError as exc:  # pragma: no cover - depends on optional packages
        raise ImportError("RAGAS is optional: pip install ragas datasets") from exc
    from ragas import metrics as rm  # pragma: no cover

    chosen = [getattr(rm, n) for n in metric_names if hasattr(rm, n)]  # pragma: no cover
    result = ragas.evaluate(Dataset.from_list(rows), metrics=chosen)  # pragma: no cover
    return {k: float(v) for k, v in dict(result).items()}  # pragma: no cover
