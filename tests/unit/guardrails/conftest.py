"""Fixtures: a mock-mode container and a controllable clock."""

from __future__ import annotations

import time

import pytest

from docthread.config import Settings
from docthread.container import DocThread
from docthread.core.models import Principal


class FakeClock:
    def __init__(self, start: float | None = None) -> None:
        self.t = time.time() if start is None else start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def make_container(tmp_path, **overrides) -> DocThread:
    base = dict(
        env="test",
        mode="mock",
        data_dir=str(tmp_path),
        database_url="sqlite:///:memory:",
        vector_store="memory",
    )
    base.update(overrides)
    return DocThread(Settings(**base))


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def c(tmp_path) -> DocThread:
    return make_container(tmp_path)


@pytest.fixture
def member() -> Principal:
    return Principal(user_id="u1", tenant_id="t1", role="member", groups=["public"])


@pytest.fixture
def admin() -> Principal:
    return Principal(user_id="u_admin", tenant_id="t1", role="admin", groups=[])


@pytest.fixture
def make():
    """Build a container with extra settings: make(tmp_path, rate_limit_per_minute=3)."""
    return make_container


@pytest.fixture
def new_clock():
    return FakeClock
