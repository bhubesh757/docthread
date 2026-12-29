"""LLM-as-judge for answer correctness (prompt judge@v1, task "judge").

Offline the FakeLLM scores by term overlap with the reference; a real model reads the prompt.
"""

from __future__ import annotations

from typing import Any

from docthread.core.errors import ProviderError
from docthread.providers.llm import parse_json

JUDGE_PROMPT = "judge@v1"


def clamp01(value: Any) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, v))


def judge_correctness(c: Any, question: str, answer: str, reference: str,
                      prompt_ref: str = JUDGE_PROMPT) -> dict[str, Any]:
    """Returns {"score": 0..1, "reason": str}. A judge failure scores None so it never fakes a pass."""
    msgs = c.prompts.get(prompt_ref).render(question=question, answer=answer, reference=reference)
    meta = {"question": question, "answer": answer, "reference": reference}
    try:
        result = c.llm.complete(msgs, task="judge", meta=meta, json_mode=True, max_tokens=200)
        data = parse_json(result.text)
    except ProviderError as exc:
        return {"score": None, "reason": f"judge failed: {exc.message}"}
    return {"score": round(clamp01(data.get("score")), 4), "reason": str(data.get("reason", ""))[:300]}
