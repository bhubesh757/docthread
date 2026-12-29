"""A small entity extractor: the first step of GraphRAG (see docs/10-multimodal.md).

It asks the LLM (task "chat") for JSON {"entities": [{"name", "type"}], "relations": [{"source", "relation",
"target"}]}. When the model does not return JSON (the offline FakeLLM does not), it falls back to
capitalised phrases so the helper still works in mock mode.
"""

from __future__ import annotations

import re
from typing import Any

from docthread.providers.llm import parse_json

_NAME_PART = r"(?:[A-Z]{1,5}-\d+[A-Za-z0-9-]*|[A-Z][a-z0-9]+|[A-Z]{2,}[0-9]*)"
_CAPS = re.compile(rf"\b{_NAME_PART}(?:\s+{_NAME_PART})*\b")
_SKIP = {"The", "A", "An", "If", "For", "On", "In", "All", "Each", "Every", "Customers", "Lines"}


def heuristic_entities(text: str) -> list[dict[str, str]]:
    seen: dict[str, dict[str, str]] = {}
    for m in _CAPS.finditer(text):
        name = m.group(0).strip()
        if name in _SKIP or len(name) < 3:
            continue
        seen.setdefault(name.lower(), {"name": name, "type": "unknown"})
    return list(seen.values())


def extract_entities(c: Any, text: str) -> dict[str, Any]:
    prompt = (
        "Extract named entities and relations from the text. Reply with JSON only: "
        '{"entities":[{"name":"","type":""}],"relations":[{"source":"","relation":"","target":""}]}'
        f"\n\nTEXT:\n{text[:6000]}"
    )
    try:
        res = c.llm.complete(
            [{"role": "user", "content": prompt}], task="chat", json_mode=True, max_tokens=600
        )
        data = parse_json(res.text)
        if isinstance(data.get("entities"), list):
            return {"entities": data["entities"], "relations": data.get("relations") or [], "method": "llm"}
    except Exception:  # noqa: BLE001,S110 - fall back to the heuristic below
        pass
    return {"entities": heuristic_entities(text), "relations": [], "method": "heuristic"}
