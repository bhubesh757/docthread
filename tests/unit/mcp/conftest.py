"""MCP tests reuse the API layer's stub components (loaded by path to avoid conftest name clashes)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

_STUBS = Path(__file__).parents[1] / "api" / "conftest.py"
if "docthread_api_stubs" not in sys.modules:
    _spec = importlib.util.spec_from_file_location("docthread_api_stubs", _STUBS)
    _mod = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
    sys.modules["docthread_api_stubs"] = _mod
    _spec.loader.exec_module(_mod)  # type: ignore[union-attr]
stubs = sys.modules["docthread_api_stubs"]


@pytest.fixture
def container(tmp_path: Any) -> Any:
    return stubs.build_container(tmp_path)


@pytest.fixture
def keys() -> dict[str, str]:
    """persona -> API key"""
    names = ["owner", "admin", "member", "crew", "viewer", "other", "platform"]
    return dict(zip(names, stubs.KEYS, strict=True))
