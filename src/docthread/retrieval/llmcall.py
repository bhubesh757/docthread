"""Small helper for the many "render a prompt, call the LLM, read JSON" steps in retrieval and agents.

Every call degrades gracefully: when the provider fails or returns bad JSON, the caller gets `None`
and falls back to a safe default (for example, the original query), so a flaky model never breaks search.
"""

from __future__ import annotations

import logging
from typing import Any

from docthread.core.errors import ProviderError
from docthread.core.models import Usage
from docthread.providers.llm import parse_json

log = logging.getLogger(__name__)


def call_json(
    c: Any, prompt_ref: str, task: str, meta: dict[str, Any], **render: Any
) -> tuple[dict[str, Any] | None, Usage]:
    """Render `prompt_ref`, call `c.llm` with the task hint and parse a JSON object.

    Returns (data or None, usage). `meta` is what FakeLLM reads offline; real models read the prompt.
    """
    prompt = c.prompts.get(prompt_ref)
    values = {**meta, **render}
    msgs = prompt.render(**{k: v for k, v in values.items() if isinstance(v, (str, int, float))})
    try:
        result = c.llm.complete(msgs, task=task, meta=meta, json_mode=True)
    except ProviderError as exc:
        log.warning("llm step %s failed: %s", task, exc)
        return None, Usage()
    try:
        return parse_json(result.text), result.usage
    except ProviderError:
        log.warning("llm step %s returned no JSON", task)
        return None, result.usage


def call_text(
    c: Any, prompt_ref: str, task: str, meta: dict[str, Any], **render: Any
) -> tuple[str | None, Usage]:
    """Like call_json but returns plain text."""
    prompt = c.prompts.get(prompt_ref)
    values = {**meta, **render}
    msgs = prompt.render(**{k: v for k, v in values.items() if isinstance(v, (str, int, float))})
    try:
        result = c.llm.complete(msgs, task=task, meta=meta)
    except ProviderError as exc:
        log.warning("llm step %s failed: %s", task, exc)
        return None, Usage()
    return result.text, result.usage
