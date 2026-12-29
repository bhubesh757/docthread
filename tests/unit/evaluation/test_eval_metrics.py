"""Hand-computed checks for every metric formula."""

from __future__ import annotations

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from docthread.evaluation import metrics as m

R = ["a", "b", "c", "d"]


def test_dedupe_keeps_first_rank():
    assert m.dedupe(["x", "y", "x", "z", "y"]) == ["x", "y", "z"]


@pytest.mark.parametrize(("ranked", "rel", "k", "want"), [
    (R, {"b"}, 1, 0.0), (R, {"b"}, 2, 1.0), (R, {"z"}, 4, 0.0), ([], {"a"}, 5, 0.0)])
def test_hit_rate(ranked, rel, k, want):
    assert m.hit_rate_at_k(ranked, rel, k) == want


def test_recall_counts_share_of_relevant_found():
    assert m.recall_at_k(R, {"b", "d"}, 3) == 0.5
    assert m.recall_at_k(R, {"b", "d"}, 4) == 1.0
    assert m.recall_at_k(R, set(), 4) == 0.0


def test_precision_divides_by_returned_results():
    assert m.precision_at_k(R, {"b", "d"}, 3) == pytest.approx(1 / 3)
    assert m.precision_at_k(R, {"b", "d"}, 4) == 0.5
    assert m.precision_at_k(["a", "b"], {"a", "b"}, 5) == 1.0  # only 2 returned
    assert m.precision_at_k([], {"a"}, 5) == 0.0


def test_reciprocal_rank_and_mrr():
    assert m.reciprocal_rank(R, {"c"}) == pytest.approx(1 / 3)
    assert m.reciprocal_rank(R, {"a", "c"}) == 1.0
    assert m.reciprocal_rank(R, {"z"}) == 0.0
    assert m.mrr([1.0, 0.5, 0.0]) == 0.5
    assert m.mrr([]) == 0.0


def test_ndcg_hand_computed():
    # relevant at ranks 2 and 4 of top 4; ideal puts them at 1 and 2
    dcg = 1 / math.log2(3) + 1 / math.log2(5)
    idcg = 1 / math.log2(2) + 1 / math.log2(3)
    assert m.ndcg_at_k(R, {"b", "d"}, 4) == pytest.approx(dcg / idcg)
    assert m.ndcg_at_k(R, {"b", "d"}, 3) == pytest.approx((1 / math.log2(3)) / idcg)
    assert m.ndcg_at_k(["b", "d"], {"b", "d"}, 5) == pytest.approx(1.0)
    assert m.ndcg_at_k(R, set(), 4) == 0.0


def test_retrieval_scores_bundle():
    s = m.retrieval_scores(R, {"a"}, 5)
    assert s == {"hit_rate": 1.0, "recall": 1.0, "precision": 0.25, "mrr": 1.0, "ndcg": 1.0}


def test_strip_citations_and_refusal():
    assert m.strip_citations("Due in 21 days [c_abc123]. Yes [c_1].") == "Due in 21 days. Yes."
    assert m.is_refusal("I don't know based on the documents I can see.")
    assert m.is_refusal("", False)
    assert m.is_refusal("Anything", True)
    assert not m.is_refusal("Bills are due 21 days after issue.")


def test_faithfulness_share_of_supported_sentences():
    cited = ["Bills are issued on the 5th working day and are due 21 days after the issue date."]
    ans = "Bills are due 21 days after the issue date [c_1]. The moon is made of green cheese."
    assert m.faithfulness(ans, cited) == 0.5
    assert m.faithfulness("Bills are due 21 days after the issue date.", cited) == 1.0
    assert m.faithfulness("Bills are due 21 days after the issue date.", []) == 0.0
    assert m.faithfulness("", cited) is None


def test_answer_relevance_is_question_term_overlap():
    # question terms: late, fee -> both in answer
    assert m.answer_relevance("What is the late fee?", "The late fee is 2% [c_1].") == 1.0
    assert m.answer_relevance("What is the late fee?", "Hello there.") == 0.0


def test_refusal_accuracy_and_false_refusals():
    outcomes = [(True, True), (True, False), (False, False), (False, True), (False, False)]
    assert m.refusal_accuracy(outcomes) == 0.5
    assert m.false_refusal_rate(outcomes) == pytest.approx(1 / 3)
    assert m.refusal_accuracy([(False, False)]) is None
    assert m.false_refusal_rate([(True, True)]) is None


def test_mean_and_percentile():
    assert m.mean([1.0, None, 0.0]) == 0.5
    assert m.mean([None]) is None
    assert m.percentile([10, 20, 30, 40], 50) == 20
    assert m.percentile([10, 20, 30, 40], 95) == 40
    assert m.percentile([], 95) == 0.0


ids = st.lists(st.sampled_from(list("abcdefgh")), max_size=10).map(m.dedupe)
rels = st.sets(st.sampled_from(list("abcdefgh")), max_size=5)


@given(ids, rels, st.integers(min_value=1, max_value=10))
def test_scores_are_bounded(ranked, rel, k):
    for v in m.retrieval_scores(ranked, rel, k).values():
        assert 0.0 <= v <= 1.0 + 1e-9


@given(ids, rels, st.integers(min_value=1, max_value=9))
def test_recall_and_hit_rate_never_drop_as_k_grows(ranked, rel, k):
    assert m.recall_at_k(ranked, rel, k + 1) >= m.recall_at_k(ranked, rel, k)
    assert m.hit_rate_at_k(ranked, rel, k + 1) >= m.hit_rate_at_k(ranked, rel, k)
