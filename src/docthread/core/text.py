"""Text helpers: tokenizing for BM25, rough token counts for budgets."""

from __future__ import annotations

import re

_WORD = re.compile(r"[A-Za-z0-9_]+(?:[-'][A-Za-z0-9_]+)*")
STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have", "how", "i",
        "in", "is", "it", "its", "of", "on", "or", "that", "the", "this", "to", "was", "what",
        "when", "where", "which", "who", "why", "will", "with", "you", "your", "do", "does", "did",
        "can", "could", "should", "would", "my", "me", "we", "our", "us", "they", "them",
    }
)


def words(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(text)]


def terms(text: str) -> list[str]:
    """Lowercased content words, stopwords removed, light plural stripping."""
    out = []
    for w in words(text):
        if w in STOPWORDS:
            continue
        if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


def count_tokens(text: str) -> int:
    """About 4 characters per token; good enough for budgets without a tokenizer download."""
    return max(1, (len(text) + 3) // 4) if text else 0


def truncate_to_tokens(text: str, budget: int) -> str:
    if count_tokens(text) <= budget:
        return text
    return text[: budget * 4].rsplit(" ", 1)[0] + " …"


def sentences(text: str) -> list[str]:
    """Split into sentences. Lines are kept apart and markdown heading lines are dropped."""
    out: list[str] = []
    for line in text.splitlines():
        line = line.strip().lstrip("-*").strip()
        if not line or line.startswith("#") or set(line) <= set("|-: "):
            continue
        out.extend(p.strip() for p in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])", line) if p.strip())
    return out


def overlap_ratio(a: str, b: str) -> float:
    """Share of a's content terms that also appear in b."""
    ta = set(terms(a))
    if not ta:
        return 0.0
    return len(ta & set(terms(b))) / len(ta)
