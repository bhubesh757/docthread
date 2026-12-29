"""Synthetic test questions generated from indexed chunks (course branch 12).

A real model gets SYNTH_PROMPT and returns JSON. Offline (or when the model's reply is not usable)
a deterministic template builds the question from the chunk's section and key terms, so the same
chunks always give the same dataset.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

from docthread.core.errors import ProviderError
from docthread.core.models import Chunk
from docthread.core.text import sentences, terms
from docthread.evaluation.dataset import EvalItem
from docthread.providers.llm import parse_json

SYNTH_SYSTEM = (
    "You write evaluation questions for a retrieval system. Read the passage and write ONE question that the "
    "passage answers on its own, plus the short answer taken from the passage. "
    'Return JSON: {"question": "...", "answer": "..."}'
)
SYNTH_USER = "Source: {source}\nPassage:\n{text}"


def _messages(chunk: Chunk) -> list[dict[str, str]]:
    return [{"role": "system", "content": SYNTH_SYSTEM},
            {"role": "user", "content": SYNTH_USER.format(source=chunk.source, text=chunk.text[:2000])}]


def _key_terms(text: str, n: int = 3) -> list[str]:
    counts = Counter(t for t in terms(text) if len(t) > 3 and not t.isdigit())
    return [t for t, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:n]]


def _body_sentence(text: str) -> str:
    for s in sentences(text):
        line = s.strip().lstrip("#-| ").strip()
        if len(terms(line)) >= 4 and not line.startswith("|"):
            return re.sub(r"^#+[^\n]*\n", "", line).strip()
    return text.strip()[:200]


def template_question(chunk: Chunk) -> tuple[str, str]:
    """Deterministic question + reference from a chunk."""
    section = chunk.metadata.get("section")
    answer = _body_sentence(chunk.text)
    keys = _key_terms(answer) or _key_terms(chunk.text)
    topic = " ".join(keys) if keys else Path(chunk.source).stem.replace("-", " ")
    where = f" in the {section} section" if section else ""
    return f"What does {Path(chunk.source).stem.replace('-', ' ')} say{where} about {topic}?", answer


def _usable(data: dict[str, Any]) -> bool:
    q = str(data.get("question", "")).strip()
    return q.endswith("?") and len(q) > 10 and bool(str(data.get("answer", "")).strip())


def generate_for_chunk(c: Any, chunk: Chunk, index: int) -> EvalItem:
    question, answer = template_question(chunk)
    try:
        result = c.llm.complete(_messages(chunk), task="chat", json_mode=True, max_tokens=200,
                                meta={"question": question, "text": chunk.text})
        data = parse_json(result.text)
        if _usable(data):
            question, answer = str(data["question"]).strip(), str(data["answer"]).strip()
    except ProviderError:
        pass  # keep the deterministic template
    return EvalItem(id=f"synth-{index:03d}", question=question, expected_sources=[Path(chunk.source).name],
                    reference_answer=answer, tags=["synthetic"],
                    groups=sorted(set(chunk.groups) | {"public"}))


def generate_dataset(c: Any, tenant_id: str = "eval", limit: int = 20) -> list[EvalItem]:
    """One question per chunk, in a stable order (source, chunk_index), up to `limit`."""
    chunks = sorted(c.store.iter_chunks(tenant_id),
                    key=lambda ch: (ch.source, int(ch.metadata.get("chunk_index", 0) or 0), ch.id))
    chunks = [ch for ch in chunks if len(terms(ch.text)) >= 5]
    return [generate_for_chunk(c, ch, i) for i, ch in enumerate(chunks[:limit], start=1)]
