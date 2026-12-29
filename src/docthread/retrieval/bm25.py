"""Okapi BM25 keyword index, kept in memory and rebuilt from the vector store at start-up."""

from __future__ import annotations

import math
import threading
from collections import Counter, defaultdict

from docthread.core.models import Chunk, ScoredChunk, SearchFilter
from docthread.core.text import terms


class BM25Index:
    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self._docs: dict[str, Chunk] = {}
        self._tf: dict[str, Counter[str]] = {}
        self._len: dict[str, int] = {}
        self._df: Counter[str] = Counter()
        self._postings: dict[str, set[str]] = defaultdict(set)
        self._lock = threading.RLock()

    def __len__(self) -> int:
        return len(self._docs)

    def add(self, chunks: list[Chunk]) -> None:
        with self._lock:
            for c in chunks:
                if c.id in self._docs:
                    self._remove_id(c.id)
                tf = Counter(terms(c.text + " " + c.source))
                self._docs[c.id], self._tf[c.id], self._len[c.id] = c, tf, sum(tf.values())
                for t in tf:
                    self._df[t] += 1
                    self._postings[t].add(c.id)

    def _remove_id(self, cid: str) -> None:
        for t in self._tf.pop(cid, Counter()):
            self._df[t] -= 1
            self._postings[t].discard(cid)
        self._docs.pop(cid, None)
        self._len.pop(cid, None)

    def remove(self, *, tenant_id: str, source: str | None = None) -> int:
        with self._lock:
            ids = [i for i, c in self._docs.items()
                   if c.tenant_id == tenant_id and (source is None or c.source == source)]
            for i in ids:
                self._remove_id(i)
            return len(ids)

    def search(self, query: str, k: int, flt: SearchFilter) -> list[ScoredChunk]:
        q = terms(query)
        with self._lock:
            n = len(self._docs) or 1
            avg = (sum(self._len.values()) / n) or 1.0
            scores: dict[str, float] = defaultdict(float)
            for t in set(q):
                df = self._df.get(t, 0)
                if not df:
                    continue
                idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
                for cid in self._postings[t]:
                    if not flt.matches(self._docs[cid]):
                        continue
                    f = self._tf[cid][t]
                    dl = self._len[cid]
                    scores[cid] += idf * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / avg))
            ranked = sorted(scores.items(), key=lambda t: -t[1])[:k]
            return [ScoredChunk(chunk=self._docs[cid], score=round(s, 6), retriever="bm25", rank=i + 1)
                    for i, (cid, s) in enumerate(ranked)]
