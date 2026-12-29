"""Versioned prompts stored as YAML (course branch 05). Reference a prompt as name@version, e.g. answer@v2."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from string import Template
from typing import Any

import yaml

from docthread.core.errors import NotFound

TEMPLATES = Path(__file__).parent / "templates"


@dataclass(frozen=True)
class Prompt:
    name: str
    version: str
    description: str
    system: str
    user: str
    json_mode: bool = False

    @property
    def ref(self) -> str:
        return f"{self.name}@{self.version}"

    def render(self, **values: Any) -> list[dict[str, str]]:
        return [
            {"role": "system", "content": Template(self.system).safe_substitute(**values).strip()},
            {"role": "user", "content": Template(self.user).safe_substitute(**values).strip()},
        ]


class PromptRegistry:
    def __init__(self, directory: Path = TEMPLATES) -> None:
        self._prompts: dict[str, Prompt] = {}
        for f in sorted(directory.glob("*.yaml")):
            data = yaml.safe_load(f.read_text())
            for version, body in data["versions"].items():
                p = Prompt(
                    name=data["name"],
                    version=version,
                    description=data.get("description", ""),
                    system=body["system"],
                    user=body["user"],
                    json_mode=body.get("json_mode", False),
                )
                self._prompts[p.ref] = p
            self._prompts[f"{data['name']}@latest"] = self._prompts[f"{data['name']}@{data['default']}"]

    def get(self, ref: str) -> Prompt:
        if "@" not in ref:
            ref = f"{ref}@latest"
        try:
            return self._prompts[ref]
        except KeyError as exc:
            raise NotFound(f"prompt {ref} not found") from exc

    def list(self) -> list[dict[str, Any]]:
        return [
            {"ref": k, "description": p.description, "json_mode": p.json_mode}
            for k, p in sorted(self._prompts.items())
            if not k.endswith("@latest")
        ]
