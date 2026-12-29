"""Shared fixtures for vector store tests. The fake Chroma/Qdrant clients live in vs_fakes.py."""

from __future__ import annotations

from typing import Any

import pytest

from docthread.config import Settings


@pytest.fixture
def settings(tmp_path: Any) -> Settings:
    return Settings(
        env="test",
        mode="mock",
        data_dir=str(tmp_path),
        database_url="sqlite:///:memory:",
        vector_store="memory",
        embedding_dim=8,
        collection="unit",
    )
