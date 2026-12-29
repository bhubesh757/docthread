"""Golden datasets: one JSON object per line in data/eval/<name>.jsonl."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, model_validator

from docthread.core.errors import NotFound, ValidationFailed

REPO_ROOT = Path(__file__).resolve().parents[3]


def _data_root() -> Path:
    """Repo checkout first; in the container image (installed wheel) use ./data under WORKDIR /app."""
    return REPO_ROOT / "data" if (REPO_ROOT / "data" / "eval").is_dir() else Path.cwd() / "data"


EVAL_DIR = Path(os.environ.get("DOCTHREAD_EVAL_DIR") or _data_root() / "eval")
SAMPLE_DOCS = Path(os.environ.get("DOCTHREAD_EVAL_DOCS_DIR") or _data_root() / "sample" / "docs")
DEFAULT_GROUPS = ["public", "field-crew"]


class EvalItem(BaseModel):
    """One golden question. `groups` are the asker's groups (default: public + field-crew)."""

    id: str
    question: str
    expected_sources: list[str] = Field(default_factory=list)
    reference_answer: str = ""
    must_refuse: bool = False
    groups: list[str] = Field(default_factory=lambda: list(DEFAULT_GROUPS))
    tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> EvalItem:
        if not self.question.strip():
            raise ValueError("question is empty")
        if self.must_refuse and self.expected_sources:
            raise ValueError(f"{self.id}: must_refuse items have no expected_sources")
        if not self.must_refuse and not self.expected_sources:
            raise ValueError(f"{self.id}: answerable items need expected_sources")
        return self


def dataset_path(name: str, directory: Path | None = None) -> Path:
    """A dataset is a name (golden -> data/eval/golden.jsonl) or a path to a .jsonl file."""
    p = Path(name)
    if p.suffix == ".jsonl" and p.exists():
        return p
    return (directory or EVAL_DIR) / f"{name}.jsonl"


def load_dataset(name: str = "golden", directory: Path | None = None) -> list[EvalItem]:
    path = dataset_path(name, directory)
    if not path.exists():
        raise NotFound(f"eval dataset {name} not found at {path}")
    items: list[EvalItem] = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            items.append(EvalItem(**json.loads(line)))
        except (json.JSONDecodeError, ValueError) as exc:
            raise ValidationFailed(f"{path.name} line {n}: {exc}") from exc
    ids = [i.id for i in items]
    if len(ids) != len(set(ids)):
        raise ValidationFailed(f"{path.name}: duplicate ids")
    return items


def save_dataset(items: list[EvalItem], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(i.model_dump()) + "\n" for i in items), encoding="utf-8")
    return path


def load_thresholds(path: Path | None = None) -> dict[str, Any]:
    """Gate thresholds from data/eval/thresholds.yaml (empty dict if the file is missing)."""
    p = path or EVAL_DIR / "thresholds.yaml"
    if not p.exists():
        return {}
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return dict(data.get("thresholds", data))


def source_groups(path: Path | None = None) -> dict[str, list[str]]:
    """Which groups each sample doc belongs to when the eval tenant is seeded."""
    p = path or EVAL_DIR / "thresholds.yaml"
    if not p.exists():
        return {}
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return {k: list(v) for k, v in (data.get("source_groups") or {}).items()}
