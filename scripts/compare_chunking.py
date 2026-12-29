"""Compare chunking strategies on the sample documents.

    python scripts/compare_chunking.py [--size 120] [--overlap 20] [--k 3]

For each strategy it ingests data/sample/docs into a fresh in-memory index (mock mode, offline) and prints
chunk count, mean tokens per chunk, and the hit rate on five made-up questions: a question is a hit when
one of the top-k chunks (vector + BM25, fused with reciprocal rank fusion) contains the expected answer.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from docthread.config import Settings  # noqa: E402
from docthread.container import DocThread  # noqa: E402
from docthread.core.models import Principal  # noqa: E402
from docthread.core.text import count_tokens  # noqa: E402

QUESTIONS: list[tuple[str, str]] = [
    ("What is the maximum late fee on one bill?", "capped at 25 dollars"),
    ("How often do SEV1 customers get SMS updates?", "every 60 minutes"),
    ("When must overhead line work stop because of wind?", "65 km/h"),
    ("How long can a customer stay on the Hardship Plan?", "up to 2 years"),
    ("Which team handles tamper sensor error E-317?", "Revenue Protection"),
]
STRATEGIES = ("fixed", "recursive", "markdown", "semantic")


def build(strategy: str, size: int, overlap: int, data_dir: str) -> tuple[DocThread, Principal]:
    settings = Settings(
        env="test",
        mode="mock",
        data_dir=data_dir,
        database_url="sqlite:///:memory:",
        vector_store="memory",
        chunk_strategy=strategy,
        chunk_size=size,
        chunk_overlap=overlap,
        pii_policy="redact",
        cache_enabled=False,
    )
    c = DocThread(settings)
    admin = Principal(user_id="compare", tenant_id="demo", role="admin", groups=["field-crew"])
    docs = ROOT / "data" / "sample" / "docs"
    for f in sorted(docs.glob("*.md")):
        groups = ["field-crew"] if f.name == "field-crew-safety.md" else ["public"]
        c.ingestor.ingest_bytes(f.read_bytes(), f.name, admin, groups)
    return c, admin


def top_k(c: DocThread, principal: Principal, question: str, k: int) -> list[str]:
    flt = c.search_filter(principal)
    vec = c.store.search(c.embedder.embed([question])[0], 20, flt)
    kw = c.bm25.search(question, 20, flt)
    scores: dict[str, float] = {}
    texts: dict[str, str] = {}
    for ranked in (vec, kw):
        for sc in ranked:
            scores[sc.chunk.id] = scores.get(sc.chunk.id, 0.0) + 1.0 / (60 + sc.rank)
            texts[sc.chunk.id] = sc.chunk.text
    best = sorted(scores, key=lambda cid: -scores[cid])[:k]
    return [texts[cid] for cid in best]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--size", type=int, default=120, help="chunk size in tokens")
    ap.add_argument("--overlap", type=int, default=20, help="chunk overlap in tokens")
    ap.add_argument("--k", type=int, default=3, help="top-k chunks checked for the answer")
    args = ap.parse_args(argv)
    print(f"chunk_size={args.size} chunk_overlap={args.overlap} k={args.k}\n")
    print(f"{'strategy':<10} {'chunks':>6} {'mean tokens':>11} {'hit rate':>8}")
    print("-" * 38)
    for strategy in STRATEGIES:
        with tempfile.TemporaryDirectory() as tmp:
            c, admin = build(strategy, args.size, args.overlap, tmp)
            chunks = list(c.store.iter_chunks("demo"))
            mean = sum(count_tokens(ch.text) for ch in chunks) / max(1, len(chunks))
            hits = sum(
                any(ans.lower() in t.lower() for t in top_k(c, admin, q, args.k)) for q, ans in QUESTIONS
            )
            print(f"{strategy:<10} {len(chunks):>6} {mean:>11.1f} {hits / len(QUESTIONS):>8.0%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
