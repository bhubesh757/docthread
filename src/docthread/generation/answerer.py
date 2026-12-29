"""Grounded generation (course branch 05): versioned prompt, structured output, checked citations,
"I don't know" handling and token streaming."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from docthread.core.errors import ProviderError
from docthread.core.models import Answer, Citation, ScoredChunk, Usage
from docthread.core.text import count_tokens, truncate_to_tokens
from docthread.prompts.registry import PromptRegistry
from docthread.providers.llm import LLM, parse_json

IDK = "I don't know based on the documents I can see."
_MARK = re.compile(r"\[([A-Za-z0-9_\-:.]+)\]")


@dataclass
class GenerationInput:
    question: str
    chunks: list[ScoredChunk]
    history: str = ""
    prompt_ref: str = "answer@v2"
    token_budget: int = 3000


@dataclass
class StreamEvent:
    type: str  # token | sources | done | error
    data: Any = None
    extra: dict[str, Any] = field(default_factory=dict)


def build_context(chunks: list[ScoredChunk], token_budget: int) -> tuple[str, list[ScoredChunk]]:
    """Numbered blocks in rank order until the token budget is spent."""
    blocks, used, kept = [], 0, []
    for sc in chunks:
        c = sc.chunk
        block = f"[{c.id}] ({c.citation_label})\n{c.text.strip()}"
        cost = count_tokens(block)
        if used + cost > token_budget:
            if not kept:
                block = truncate_to_tokens(block, token_budget)
            else:
                break
        blocks.append(block)
        kept.append(sc)
        used += cost
    return "\n\n".join(blocks), kept


def citations_from(ids: list[str], text: str, kept: list[ScoredChunk]) -> tuple[list[Citation], list[str]]:
    """Map cited ids to retrieved chunks. Returns (valid citations, invalid ids)."""
    by_id = {sc.chunk.id: sc for sc in kept}
    wanted = list(dict.fromkeys([*ids, *_MARK.findall(text)]))
    valid, invalid = [], []
    for cid in wanted:
        sc = by_id.get(cid)
        if sc is None:
            invalid.append(cid)
            continue
        valid.append(
            Citation(
                chunk_id=cid,
                source=sc.chunk.source,
                label=sc.chunk.citation_label,
                quote=sc.chunk.text.strip()[:240],
                score=round(sc.score, 4),
            )
        )
    return valid, invalid


def strip_invalid_markers(text: str, invalid: list[str]) -> str:
    for cid in invalid:
        text = text.replace(f"[{cid}]", "")
    return re.sub(r"\s{2,}", " ", text).strip()


class Answerer:
    def __init__(self, llm: LLM, prompts: PromptRegistry) -> None:
        self.llm = llm
        self.prompts = prompts

    def _messages(
        self, gi: GenerationInput, ref: str
    ) -> tuple[list[dict[str, str]], list[ScoredChunk], dict[str, Any]]:
        context, kept = build_context(gi.chunks, gi.token_budget)
        prompt = self.prompts.get(ref)
        msgs = prompt.render(
            question=gi.question, context=context or "(no context)", history=gi.history or "(none)"
        )
        meta = {
            "question": gi.question,
            "chunks": [{"id": sc.chunk.id, "text": sc.chunk.text} for sc in kept],
        }
        return msgs, kept, meta

    def generate(self, gi: GenerationInput) -> Answer:
        if not gi.chunks:
            return Answer(answer=IDK, refused=True, confidence=0.0)
        msgs, kept, meta = self._messages(gi, gi.prompt_ref)
        usage = Usage()
        for attempt in range(2):  # one regeneration if every citation is invalid
            result = self.llm.complete(msgs, task="answer", meta=meta, json_mode=True)
            usage = usage + result.usage
            try:
                data = parse_json(result.text)
            except ProviderError:
                data = {"answer": result.text, "citations": [], "confidence": 0.5}
            text = str(data.get("answer", "")).strip()
            cites, invalid = citations_from([str(i) for i in data.get("citations", [])], text, kept)
            if invalid and not cites and attempt == 0 and not is_idk(text):
                continue
            text = strip_invalid_markers(text, invalid)
            refused = is_idk(text)
            return Answer(
                answer=IDK if refused else text,
                citations=[] if refused else cites,
                confidence=0.0 if refused else float(data.get("confidence", 0.5) or 0.5),
                refused=refused,
                usage=usage,
                trace=[{"step": "generate", "prompt": gi.prompt_ref, "invalid_citations": invalid}],
            )
        return Answer(answer=IDK, refused=True, usage=usage)

    def stream(self, gi: GenerationInput) -> Iterator[StreamEvent]:
        """Yields token events, then one sources event with only the citations actually used."""
        if not gi.chunks:
            yield StreamEvent("token", IDK)
            yield StreamEvent("sources", [], {"refused": True, "text": IDK})
            return
        msgs, kept, meta = self._messages(gi, "answer_stream@v1")
        parts: list[str] = []
        for tok in self.llm.stream(msgs, task="answer_stream", meta=meta):
            parts.append(tok)
            yield StreamEvent("token", tok)
        text = "".join(parts).strip()
        cites, invalid = citations_from([], text, kept)
        yield StreamEvent(
            "sources",
            [c.model_dump() for c in cites],
            {
                "refused": is_idk(text),
                "invalid_citations": invalid,
                "text": strip_invalid_markers(text, invalid),
            },
        )


def is_idk(text: str) -> bool:
    t = text.lower()
    return not t.strip() or t.startswith("i don't know") or t.startswith("i do not know")
