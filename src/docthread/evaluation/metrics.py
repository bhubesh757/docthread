"""Evaluation maths (course branch 12). Pure functions, no I/O, so every formula is unit-tested by hand.

Retrieval metrics work on a *ranked list of ids* (DocThread uses source names, de-duplicated in rank order)
and a *set of relevant ids*. Answer metrics work on plain text.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence

from docthread.core.text import overlap_ratio, sentences

_CITE_MARK = re.compile(r"\s*\[[A-Za-z0-9_\-:.]+\]")
REFUSAL_PHRASES = (
    "i don't know", "i do not know", "i can't answer", "i cannot answer", "not in the documents",
    "no information", "i couldn't find", "i could not find",
)


# --------------------------------------------------------------------------- retrieval


def dedupe(ranked: Iterable[str]) -> list[str]:
    """Keep the first occurrence of each id, in rank order (several chunks of one source count once)."""
    return list(dict.fromkeys(ranked))


def hit_rate_at_k(ranked: Sequence[str], relevant: set[str], k: int) -> float:
    """1.0 if any relevant id is in the top k, else 0.0."""
    return 1.0 if any(r in relevant for r in ranked[:k]) else 0.0


def recall_at_k(ranked: Sequence[str], relevant: set[str], k: int) -> float:
    """Share of the relevant ids found in the top k. Defined as 0.0 when nothing is relevant."""
    if not relevant:
        return 0.0
    return len(set(ranked[:k]) & relevant) / len(relevant)


def precision_at_k(ranked: Sequence[str], relevant: set[str], k: int) -> float:
    """Share of the top-k results that are relevant.

    The denominator is the number of results actually returned in the top k (at most k), so a
    retriever that returns 2 perfect results scores 1.0, not 0.4. Empty result lists score 0.0.
    """
    top = ranked[:k]
    if not top:
        return 0.0
    return sum(1 for r in top if r in relevant) / len(top)


def reciprocal_rank(ranked: Sequence[str], relevant: set[str]) -> float:
    """1 / rank of the first relevant id (rank starts at 1). 0.0 if none is relevant."""
    for i, r in enumerate(ranked, start=1):
        if r in relevant:
            return 1.0 / i
    return 0.0


def mrr(per_question_ranks: Iterable[float]) -> float:
    """Mean reciprocal rank over questions: pass the reciprocal_rank of each question."""
    values = list(per_question_ranks)
    return sum(values) / len(values) if values else 0.0


def ndcg_at_k(ranked: Sequence[str], relevant: set[str], k: int) -> float:
    """Binary-relevance nDCG@k: DCG = sum(rel_i / log2(i + 1)), normalised by the best possible DCG."""
    if not relevant:
        return 0.0
    dcg = sum(1.0 / math.log2(i + 1) for i, r in enumerate(ranked[:k], start=1) if r in relevant)
    ideal_hits = min(len(relevant), k)
    idcg = sum(1.0 / math.log2(i + 1) for i in range(1, ideal_hits + 1))
    return dcg / idcg if idcg else 0.0


def retrieval_scores(ranked: Sequence[str], relevant: set[str], k: int) -> dict[str, float]:
    """All retrieval metrics for one question."""
    return {
        "hit_rate": hit_rate_at_k(ranked, relevant, k),
        "recall": recall_at_k(ranked, relevant, k),
        "precision": precision_at_k(ranked, relevant, k),
        "mrr": reciprocal_rank(ranked, relevant),
        "ndcg": ndcg_at_k(ranked, relevant, k),
    }


# --------------------------------------------------------------------------- answers


def strip_citations(text: str) -> str:
    """Remove inline [chunk_id] markers so they do not count as words."""
    return _CITE_MARK.sub("", text).strip()


def is_refusal(answer_text: str, refused_flag: bool = False) -> bool:
    """True when the answer declines to answer (the pipeline flag or a known refusal phrase)."""
    if refused_flag:
        return True
    t = answer_text.strip().lower()
    return not t or any(t.startswith(p) or p in t[:80] for p in REFUSAL_PHRASES)


def faithfulness(answer_text: str, cited_texts: Sequence[str],
                 support_threshold: float = 0.5) -> float | None:
    """Share of answer sentences supported by the cited chunks.

    A sentence is supported when at least `support_threshold` of its content terms appear in one
    cited chunk. Returns None when there is nothing to judge (no sentences), so callers can skip it.
    With no cited chunks every sentence is unsupported (score 0.0).
    """
    sents = [s for s in (strip_citations(x) for x in sentences(strip_citations(answer_text))) if s]
    if not sents:
        return None
    supported = sum(1 for s in sents if any(overlap_ratio(s, c) >= support_threshold for c in cited_texts))
    return supported / len(sents)


def answer_relevance(question: str, answer_text: str) -> float:
    """Share of the question's content terms that the answer mentions (a cheap, offline relevance proxy)."""
    return overlap_ratio(question, strip_citations(answer_text))


def refusal_accuracy(outcomes: Iterable[tuple[bool, bool]]) -> float | None:
    """Share of must-refuse questions that were refused. Each outcome is (must_refuse, refused)."""
    relevant = [refused for must, refused in outcomes if must]
    if not relevant:
        return None
    return sum(1 for r in relevant if r) / len(relevant)


def false_refusal_rate(outcomes: Iterable[tuple[bool, bool]]) -> float | None:
    """Share of answerable questions that were wrongly refused."""
    relevant = [refused for must, refused in outcomes if not must]
    if not relevant:
        return None
    return sum(1 for r in relevant if r) / len(relevant)


def mean(values: Iterable[float | None]) -> float | None:
    """Average ignoring None. None when there is nothing to average."""
    vals = [v for v in values if v is not None]
    return round(sum(vals) / len(vals), 4) if vals else None


def percentile(values: Sequence[float], q: float) -> float:
    """Nearest-rank percentile (q in 0..100). 0.0 for an empty list."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]
