"""CLI tests reuse the API layer's stubs (loaded by path) and also build real containers."""

from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path
from typing import Any

import pytest

from docthread.cli import main
from docthread.config import Settings
from docthread.container import DocThread

_STUBS = Path(__file__).parents[1] / "api" / "conftest.py"
if "docthread_api_stubs" not in sys.modules:
    _spec = importlib.util.spec_from_file_location("docthread_api_stubs", _STUBS)
    _mod = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
    sys.modules["docthread_api_stubs"] = _mod
    _spec.loader.exec_module(_mod)  # type: ignore[union-attr]
stubs = sys.modules["docthread_api_stubs"]


@pytest.fixture
def stub_container(tmp_path: Any) -> Any:
    return stubs.build_container(tmp_path)


@pytest.fixture
def real_container(tmp_path: Any) -> DocThread:
    return DocThread(
        Settings(
            env="test",
            mode="mock",
            data_dir=str(tmp_path),
            database_url="sqlite:///:memory:",
            vector_store="memory",
            sql_route_db=str(tmp_path / "brightvale.db"),
        )
    )


@pytest.fixture
def run() -> Any:
    """run(argv, container) -> (exit_code, stdout_text)"""

    def _run(argv: list[str], container: Any = None) -> tuple[int, str]:
        out = io.StringIO()
        code = main(argv, container=container, stdout=out)
        return code, out.getvalue()

    return _run
