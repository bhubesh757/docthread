"""Fixtures for worker tests."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from docthread.config import Settings
from docthread.container import DocThread
from docthread.core.models import Principal


@pytest.fixture
def make_container(tmp_path: Any) -> Callable[..., DocThread]:
    def _make(**overrides: Any) -> DocThread:
        base: dict[str, Any] = dict(
            env="test",
            mode="mock",
            data_dir=str(tmp_path),
            cache_enabled=False,
            database_url="sqlite:///:memory:",
            vector_store="memory",
            queue_backend="inline",
        )
        base.update(overrides)
        return DocThread(Settings(**base))

    return _make


@pytest.fixture
def c(make_container: Callable[..., DocThread]) -> DocThread:
    return make_container()


@pytest.fixture
def no_sleep(c: DocThread) -> list[float]:
    """Replace the queue's backoff sleep with a recorder."""
    slept: list[float] = []
    c.jobs.sleep = slept.append
    return slept


@pytest.fixture
def member() -> Principal:
    return Principal(user_id="u1", tenant_id="t1", role="member", groups=["public"])


@pytest.fixture
def member2() -> Principal:
    return Principal(user_id="u2", tenant_id="t1", role="member", groups=["public"])


@pytest.fixture
def admin() -> Principal:
    return Principal(user_id="a1", tenant_id="t1", role="admin", groups=[])


@pytest.fixture
def outsider() -> Principal:
    return Principal(user_id="x1", tenant_id="t2", role="admin", groups=[])
