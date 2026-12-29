"""Optional NVIDIA NeMo Guardrails adapter (see docs/14b-guardrails-frameworks.md).

Install with `pip install nemoguardrails`, write a rails config folder (config.yml + .co flows), then set
DOCTHREAD_GUARD_BACKEND=nemo and DOCTHREAD_NEMO_CONFIG_PATH=/path/to/config. The container change that picks this
class is listed in the docs; until then you can wire it by hand: `DocThread(settings, guards=NemoGuardrails(c))`.

NeMo runs the *input* rails (jailbreak / self-check prompts written in Colang) on each question. Retrieved
text screening and output checks (PII, secrets, grounding) stay with the built-in engine, which is cheap and
deterministic, unless `delegate_output=True` asks NeMo's output rails to judge the answer too.
"""

from __future__ import annotations

from typing import Any

from docthread.core.contracts import GuardResult
from docthread.core.models import Answer, Principal, ScoredChunk
from docthread.guardrails.engine import Guardrails
from docthread.observability.metrics import GUARDRAIL

DEFAULT_REFUSALS = ("i'm sorry, i can't respond to that", "i can't help with that", "i cannot answer that")


class NemoGuardrails:
    """GuardrailsPort backed by NeMo Guardrails, with the built-in engine as the second line."""

    def __init__(
        self,
        c: Any,
        config_path: str | None = None,
        *,
        rails: Any = None,
        delegate_output: bool = False,
        refusals: tuple[str, ...] = DEFAULT_REFUSALS,
    ) -> None:
        self.c = c
        self.builtin = Guardrails(c)
        self.delegate_output = delegate_output
        self.refusals = tuple(r.lower() for r in refusals)
        self.rails = rails or self._load(config_path or getattr(c.settings, "nemo_config_path", None))

    @staticmethod
    def _load(path: str | None) -> Any:
        if not path:
            raise ValueError("set DOCTHREAD_NEMO_CONFIG_PATH to a NeMo Guardrails config folder")
        try:
            from nemoguardrails import LLMRails, RailsConfig  # lazy: optional dependency
        except ImportError as exc:
            raise RuntimeError("NeMo Guardrails is not installed: pip install nemoguardrails") from exc
        return LLMRails(RailsConfig.from_path(path))

    def _run(self, messages: list[dict[str, str]], rails: list[str]) -> str:
        try:
            result = self.rails.generate(messages=messages, options={"rails": rails})
        except TypeError:  # older releases have no options argument
            result = self.rails.generate(messages=messages)
        if isinstance(result, dict):
            return str(result.get("content", ""))
        response = getattr(result, "response", result)
        if isinstance(response, list) and response:
            return str(response[-1].get("content", ""))
        return str(response or "")

    def _refused(self, text: str) -> bool:
        low = text.strip().lower()
        return any(low.startswith(r) for r in self.refusals)

    def check_input(self, text: str, principal: Principal) -> GuardResult:
        first = self.builtin.check_input(text, principal)  # cheap rules and PII redaction first
        if not first.allowed:
            return first
        reply = self._run([{"role": "user", "content": first.text}], ["input"])
        if self._refused(reply):
            GUARDRAIL.labels("input", "nemo_rail", "block").inc()
            return GuardResult(
                False,
                first.text,
                ["blocked by NeMo input rail", *first.reasons],
                sorted({*first.categories, "nemo_rail"}),
            )
        return first

    def screen_retrieved(self, chunks: list[ScoredChunk]) -> list[ScoredChunk]:
        return self.builtin.screen_retrieved(chunks)

    def check_output(self, answer: Answer, chunks: list[ScoredChunk]) -> Answer:
        checked = self.builtin.check_output(answer, chunks)
        if not self.delegate_output or checked.refused:
            return checked
        reply = self._run(
            [{"role": "user", "content": "(answer check)"}, {"role": "assistant", "content": checked.answer}],
            ["output"],
        )
        if self._refused(reply):
            GUARDRAIL.labels("output", "nemo_rail", "block").inc()
            checked.answer, checked.refused, checked.citations = reply, True, []
        return checked
