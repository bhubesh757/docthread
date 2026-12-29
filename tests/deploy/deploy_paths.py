"""Shared paths for deploy tests (a plain module, not a conftest, so names never clash across folders)."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
CHART = DEPLOY / "helm" / "docthread"
GITHUB = ROOT / ".github"
