"""Embedding providers. HashEmbedder is offline and deterministic: good for tests, fair for demos."""

from __future__ import annotations

import hashlib
import math
from typing import Any, Protocol

import httpx

from docthread.core.errors import ProviderError
from docthread.core.text import terms


class Embedder(Protocol):
    dim: int
    name: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class HashEmbedder:
    """Feature hashing of word unigrams and character trigrams, L2-normalised."""

    name = "hash"

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim

    def _bucket(self, feat: str) -> tuple[int, float]:
        h = int.from_bytes(hashlib.blake2b(feat.encode(), digest_size=8).digest(), "big")
        return h % self.dim, 1.0 if (h >> 63) & 1 else -1.0

    def embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        toks = terms(text)
        for t in toks:
            i, s = self._bucket("w:" + t)
            vec[i] += 2.0 * s
            for j in range(max(1, len(t) - 2)):
                i, s = self._bucket("c:" + t[j : j + 3])
                vec[i] += 0.5 * s
        for a, b in zip(toks, toks[1:], strict=False):
            i, s = self._bucket(f"b:{a}_{b}")
            vec[i] += 1.0 * s
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_one(t) for t in texts]


class OpenAICompatEmbedder:
    def __init__(
        self,
        model: str,
        *,
        base_url: str,
        api_key: str | None,
        dim: int,
        timeout: float = 30.0,
        batch_size: int = 64,
        client: httpx.Client | None = None,
    ) -> None:
        self.name, self.model, self.dim, self.batch_size = model, model, dim, batch_size
        self.base_url = base_url.rstrip("/")
        self.client = client or httpx.Client(timeout=timeout)
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self.batch_size):
            batch = texts[i : i + self.batch_size]
            try:
                r = self.client.post(
                    f"{self.base_url}/embeddings",
                    headers=self.headers,
                    json={"model": self.model, "input": batch},
                )
            except httpx.HTTPError as exc:
                raise ProviderError(f"embeddings: {exc}") from exc
            if r.status_code >= 400:
                raise ProviderError(f"embeddings: HTTP {r.status_code}")
            out.extend(d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"]))
        return out


class SentenceTransformerEmbedder:
    def __init__(self, model: str) -> None:
        from sentence_transformers import SentenceTransformer  # optional extra

        self.name = model
        self._m = SentenceTransformer(model)
        self.dim = int(self._m.get_sentence_embedding_dimension())

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [list(map(float, v)) for v in self._m.encode(texts, normalize_embeddings=True)]


def build_embedder(settings: Any) -> Embedder:
    if settings.is_mock or settings.embedding_provider == "hash":
        return HashEmbedder(settings.embedding_dim)
    key = settings.llm_api_key.get_secret_value() if settings.llm_api_key else None
    if settings.embedding_provider == "sentence-transformers":
        return SentenceTransformerEmbedder(settings.embedding_model)
    base = settings.llm_base_url or (
        "http://localhost:11434/v1"
        if settings.embedding_provider == "ollama"
        else "https://api.openai.com/v1"
    )
    return OpenAICompatEmbedder(
        settings.embedding_model,
        base_url=base,
        api_key=key,
        dim=settings.embedding_dim,
        batch_size=settings.embedding_batch_size,
    )
