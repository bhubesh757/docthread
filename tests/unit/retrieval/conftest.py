"""Fixtures for retrieval tests. Helpers live in docthread_retrieval_samples.py (a unique module name, so test
files can import them even when every test folder has its own conftest.py)."""

from __future__ import annotations

from pathlib import Path

import pytest
from docthread_retrieval_samples import build_container, load_samples

from docthread.container import DocThread
from docthread.core.models import Principal


@pytest.fixture
def container(tmp_path: Path) -> DocThread:
    c = build_container(tmp_path)
    load_samples(c, "t1")
    return c


@pytest.fixture
def principal() -> Principal:
    return Principal(user_id="u1", tenant_id="t1", role="member", groups=["public"])


@pytest.fixture
def crew() -> Principal:
    return Principal(user_id="u2", tenant_id="t1", role="member", groups=["field-crew"])
