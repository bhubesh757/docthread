from __future__ import annotations

from docthread.core.errors import ProviderError
from docthread.core.models import Chunk
from docthread.evaluation.judge import clamp01, judge_correctness
from docthread.evaluation.synthetic import generate_dataset, generate_for_chunk, template_question
from docthread.providers.llm import LLMResult


def test_judge_scores_overlap_offline(fake_c):
    good = judge_correctness(fake_c, "When are bills due?", "Bills are due 21 days after issue.",
                             "Bills are due 21 days after the issue date.")
    bad = judge_correctness(fake_c, "When are bills due?", "Cats like fish.",
                            "Bills are due 21 days after issue.")
    assert 0.0 <= bad["score"] < good["score"] <= 1.0
    assert "judge" in fake_c.llm.calls


def test_judge_failure_scores_none(fake_c):
    class Broken:
        def complete(self, *a, **k):
            raise ProviderError("down")

    fake_c.llm = Broken()
    assert judge_correctness(fake_c, "q", "a", "r")["score"] is None


def test_judge_handles_non_json(fake_c):
    class Prose:
        def complete(self, *a, **k):
            return LLMResult("no json here")

    fake_c.llm = Prose()
    assert judge_correctness(fake_c, "q", "a", "r")["score"] is None


def test_clamp():
    assert clamp01("2") == 1.0 and clamp01(-1) == 0.0 and clamp01("x") == 0.0 and clamp01(0.4) == 0.4


CHUNK = Chunk(id="c_1", text="## Late payments\nA late fee of 2% of the unpaid balance is charged when a "
              "bill is unpaid 30 days after the issue date.", source="docs/billing-policy.md",
              tenant_id="eval",
              metadata={"section": "Late payments"})


def test_template_question_is_deterministic():
    q1, a1 = template_question(CHUNK)
    assert (q1, a1) == template_question(CHUNK)
    assert q1.endswith("?") and "billing policy" in q1 and "Late payments" in q1
    assert "late fee" in a1


def test_generate_for_chunk_offline_uses_template(fake_c):
    item = generate_for_chunk(fake_c, CHUNK, 1)
    assert item.id == "synth-001" and item.expected_sources == ["billing-policy.md"]
    assert item.question == template_question(CHUNK)[0]
    assert "chat" in fake_c.llm.calls


def test_generate_uses_model_json_when_usable(fake_c):
    class Model:
        def complete(self, *a, **k):
            return LLMResult('{"question": "How big is the late fee?", "answer": "2% of the balance"}')

    fake_c.llm = Model()
    item = generate_for_chunk(fake_c, CHUNK, 2)
    assert item.question == "How big is the late fee?" and item.reference_answer == "2% of the balance"


def test_generate_dataset_from_store(fake_c):
    from docthread.evaluation.runner import ensure_eval_corpus

    ensure_eval_corpus(fake_c)
    a = generate_dataset(fake_c, limit=5)
    b = generate_dataset(fake_c, limit=5)
    assert len(a) == 5 and [i.question for i in a] == [i.question for i in b]
