"""Chunkers turn one Document into retrieval-sized pieces.

Strategies (pick with DOCTHREAD_CHUNK_STRATEGY):
- fixed:     pack words into windows of `chunk_size` tokens, `chunk_overlap` tokens shared between windows.
- recursive: split by paragraph, then line, then sentence, then word, only where a piece is still too big.
- markdown:  split on headings first and keep the heading path ("Billing > Late payments") as `section`.
- semantic:  embed sentences and start a new chunk where similarity to the next sentence drops sharply.

Every chunk's text is an exact slice of the source text (no rewriting), so citations quote real words.
Sizes are in tokens as counted by `docthread.core.text.count_tokens`.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from docthread.core.models import Document
from docthread.core.text import count_tokens

Span = tuple[int, int]

_SENT_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])")
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")


@dataclass
class TextChunk:
    text: str
    start: int = 0
    end: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)


class Chunker(Protocol):
    name: str

    def split(self, doc: Document) -> list[TextChunk]: ...


# --------------------------------------------------------------------------- span helpers


def _tok(text: str, s: int, e: int) -> int:
    return count_tokens(text[s:e])


def _split_on(text: str, s: int, e: int, pattern: re.Pattern[str]) -> list[Span]:
    """Split [s, e) after each match of `pattern`; separators stay with the piece before them."""
    out, cur = [], s
    for m in pattern.finditer(text, s, e):
        if m.end() > cur:
            out.append((cur, m.end()))
            cur = m.end()
    if cur < e:
        out.append((cur, e))
    return [sp for sp in out if sp[1] > sp[0]]


_LEVELS: list[re.Pattern[str]] = [re.compile(r"\n\s*\n"), re.compile(r"\n"), _SENT_END, re.compile(r"\s+")]


def _hard_cut(s: int, e: int, size: int) -> list[Span]:
    step = max(1, size * 4)
    return [(i, min(e, i + step)) for i in range(s, e, step)]


def recursive_spans(text: str, s: int, e: int, size: int, level: int = 0) -> list[Span]:
    """Break [s, e) into pieces no bigger than `size` tokens, using the coarsest separator that works."""
    if _tok(text, s, e) <= size:
        return [(s, e)]
    if level >= len(_LEVELS):
        return _hard_cut(s, e, size)
    pieces = _split_on(text, s, e, _LEVELS[level])
    if len(pieces) <= 1:
        return recursive_spans(text, s, e, size, level + 1)
    out: list[Span] = []
    for ps, pe in pieces:
        out += recursive_spans(text, ps, pe, size, level + 1) if _tok(text, ps, pe) > size else [(ps, pe)]
    return out


def word_spans(text: str, s: int, e: int, size: int) -> list[Span]:
    out: list[Span] = []
    for ps, pe in _split_on(text, s, e, re.compile(r"\s+")):
        out += _hard_cut(ps, pe, size) if _tok(text, ps, pe) > size else [(ps, pe)]
    return out


def pack(text: str, pieces: list[Span], size: int, overlap: int) -> list[Span]:
    """Greedily join consecutive pieces up to `size` tokens; start each next window `overlap` tokens back."""
    out: list[Span] = []
    i, n = 0, len(pieces)
    while i < n:
        j = i
        while j + 1 < n and _tok(text, pieces[i][0], pieces[j + 1][1]) <= size:
            j += 1
        out.append((pieces[i][0], pieces[j][1]))
        if j + 1 >= n:
            break
        nxt = j + 1
        while nxt - 1 > i and _tok(text, pieces[nxt - 1][0], pieces[j][1]) <= overlap:
            nxt -= 1
        i = nxt
    return out


def _to_chunks(text: str, spans: list[Span], meta: dict[str, Any] | None = None) -> list[TextChunk]:
    out = []
    for s, e in spans:
        # trim whitespace but keep the slice exact
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if e > s:
            out.append(TextChunk(text=text[s:e], start=s, end=e, metadata=dict(meta or {})))
    return out


# --------------------------------------------------------------------------- strategies


class FixedChunker:
    name = "fixed"

    def __init__(self, chunk_size: int = 800, chunk_overlap: int = 120) -> None:
        self.size, self.overlap = max(8, chunk_size), max(0, min(chunk_overlap, chunk_size // 2))

    def split_text(
        self, text: str, s: int = 0, e: int | None = None, meta: dict[str, Any] | None = None
    ) -> list[TextChunk]:
        e = len(text) if e is None else e
        return _to_chunks(text, pack(text, word_spans(text, s, e, self.size), self.size, self.overlap), meta)

    def split(self, doc: Document) -> list[TextChunk]:
        return self.split_text(doc.text)


class RecursiveChunker(FixedChunker):
    name = "recursive"

    def split_text(
        self, text: str, s: int = 0, e: int | None = None, meta: dict[str, Any] | None = None
    ) -> list[TextChunk]:
        e = len(text) if e is None else e
        pieces = recursive_spans(text, s, e, self.size)
        return _to_chunks(text, pack(text, pieces, self.size, self.overlap), meta)


def markdown_sections(text: str) -> list[tuple[int, int, str]]:
    """(start, end, heading path) for each section. Headings inside code fences are ignored."""
    bounds: list[tuple[int, str]] = []
    path: list[tuple[int, str]] = []
    in_fence, pos = False, 0
    for line in text.splitlines(keepends=True):
        if _FENCE.match(line):
            in_fence = not in_fence
        m = None if in_fence else _HEADING.match(line.rstrip("\r\n"))
        if m:
            level, title = len(m.group(1)), m.group(2).strip()
            path = [p for p in path if p[0] < level] + [(level, title)]
            bounds.append((pos, " > ".join(t for _, t in path)))
        pos += len(line)
    if not bounds or bounds[0][0] > 0:
        bounds.insert(0, (0, ""))
    out = []
    for k, (start, section) in enumerate(bounds):
        end = bounds[k + 1][0] if k + 1 < len(bounds) else len(text)
        if end > start:
            out.append((start, end, section))
    return out


class MarkdownChunker:
    name = "markdown"

    def __init__(self, chunk_size: int = 800, chunk_overlap: int = 120) -> None:
        self.inner = RecursiveChunker(chunk_size, chunk_overlap)

    def split(self, doc: Document) -> list[TextChunk]:
        out: list[TextChunk] = []
        for s, e, section in markdown_sections(doc.text):
            meta = {"section": section} if section else {}
            out += self.inner.split_text(doc.text, s, e, meta)
        return out


def sentence_spans(text: str) -> list[Span]:
    spans: list[Span] = []
    for ps, pe in _split_on(text, 0, len(text), re.compile(r"\n\s*\n")):
        spans += _split_on(text, ps, pe, _SENT_END)
    return [sp for sp in spans if text[sp[0] : sp[1]].strip()]


def _percentile(values: list[float], pct: float) -> float:
    vals = sorted(values)
    if not vals:
        return 0.0
    k = (len(vals) - 1) * pct / 100
    lo, hi = int(k), min(int(k) + 1, len(vals) - 1)
    return vals[lo] + (vals[hi] - vals[lo]) * (k - lo)


class SemanticChunker:
    """Start a new chunk where the cosine similarity between neighbouring sentences is in the lowest
    `breakpoint_percentile` percent. Groups still larger than `chunk_size` are split recursively."""

    name = "semantic"

    def __init__(
        self,
        embed: Callable[[list[str]], list[list[float]]],
        chunk_size: int = 800,
        chunk_overlap: int = 120,
        breakpoint_percentile: float = 25.0,
    ) -> None:
        self.embed = embed
        self.size = max(8, chunk_size)
        self.pct = breakpoint_percentile
        self.fallback = RecursiveChunker(chunk_size, chunk_overlap)

    def split(self, doc: Document) -> list[TextChunk]:
        from docthread.providers.embeddings import cosine

        text = doc.text
        sents = sentence_spans(text)
        if len(sents) < 3:
            return self.fallback.split(doc)
        vecs = self.embed([text[s:e] for s, e in sents])
        sims = [cosine(a, b) for a, b in zip(vecs, vecs[1:], strict=False)]
        cut = _percentile(sims, self.pct)
        groups: list[Span] = []
        start = sents[0][0]
        for k, sim in enumerate(sims):
            too_big = _tok(text, start, sents[k + 1][1]) > self.size
            if sim < cut or too_big:
                groups.append((start, sents[k][1]))
                start = sents[k + 1][0]
        groups.append((start, sents[-1][1]))
        out: list[TextChunk] = []
        for s, e in groups:
            out += (
                self.fallback.split_text(text, s, e)
                if _tok(text, s, e) > self.size
                else _to_chunks(text, [(s, e)])
            )
        return out


def build_chunker(
    strategy: str,
    chunk_size: int = 800,
    chunk_overlap: int = 120,
    embed: Callable[[list[str]], list[list[float]]] | None = None,
    **kw: Any,
) -> Chunker:
    if strategy == "fixed":
        return FixedChunker(chunk_size, chunk_overlap)
    if strategy == "recursive":
        return RecursiveChunker(chunk_size, chunk_overlap)
    if strategy == "markdown":
        return MarkdownChunker(chunk_size, chunk_overlap)
    if strategy == "semantic":
        if embed is None:
            raise ValueError("semantic chunking needs an embed function")
        return SemanticChunker(embed, chunk_size, chunk_overlap, kw.get("breakpoint_percentile", 25.0))
    raise ValueError(f"unknown chunk strategy '{strategy}'")


def chunker_from_container(c: Any, strategy: str | None = None) -> Chunker:
    s = c.settings
    strat = strategy or s.chunk_strategy
    return build_chunker(
        strat,
        s.chunk_size,
        s.chunk_overlap,
        embed=(lambda texts: c.embedder.embed(texts)) if strat == "semantic" else None,
        breakpoint_percentile=getattr(s, "semantic_breakpoint_percentile", 25.0),
    )


def contextual_text(text: str, source: str, section: str | None = None, page: int | None = None) -> str:
    """Text used for EMBEDDING only: a short header so a chunk carries its document context."""
    parts = [f"Source: {source}"]
    if page is not None:
        parts.append(f"Page: {page}")
    if section:
        parts.append(f"Section: {section}")
    return " | ".join(parts) + "\n\n" + text
