"""LLM provider chosen at run time in Settings. The API key is stored encrypted in the database.

With nothing saved, the DOCTHREAD_LLM_* environment settings apply, as before. A saved choice is picked up
by every process (API, worker) within a few seconds, without a restart.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import threading
import time
from datetime import UTC, datetime
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from docthread.core.errors import ProviderError, ValidationFailed
from docthread.providers.llm import LLM, AnthropicLLM, OpenAICompatLLM, ResilientLLM, build_llm

log = logging.getLogger("docthread.llm_settings")

# provider -> (label, base URL, default model). Fixed URLs: a saved key only ever goes to its own provider.
PRESETS: dict[str, tuple[str, str, str]] = {
    "gemini": ("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-flash-latest"),
    "groq": ("Groq", "https://api.groq.com/openai/v1", "llama-3.3-70b-versatile"),
    "openai": ("OpenAI", "https://api.openai.com/v1", "gpt-4o-mini"),
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1", "openrouter/free"),
    "anthropic": ("Anthropic Claude", "", "claude-haiku-5-5"),
    "custom": ("Other (OpenAI-compatible)", "", ""),
}
RECHECK_S = 5.0


def _fernet(settings: Any) -> Fernet:
    secret = settings.jwt_secret.get_secret_value().encode()
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"llm-key:" + secret).digest()))


def _table(db: Any) -> None:
    db.executescript("""
    CREATE TABLE IF NOT EXISTS llm_config (
        id TEXT PRIMARY KEY, provider TEXT NOT NULL, model TEXT NOT NULL, base_url TEXT NOT NULL DEFAULT '',
        api_key_enc TEXT NOT NULL, key_hint TEXT NOT NULL, updated_at TEXT NOT NULL)
    """)


def make_llm(settings: Any, provider: str, model: str, base_url: str, api_key: str) -> LLM:
    if provider == "anthropic":
        return AnthropicLLM(model, api_key=api_key, timeout=settings.llm_timeout_s)
    return OpenAICompatLLM(model, base_url=base_url, api_key=api_key, timeout=settings.llm_timeout_s)


class SwitchableLLM:
    """Stands in for ResilientLLM and swaps the model behind it when the saved choice changes."""

    def __init__(self, c: Any) -> None:
        self._c = c
        self._default = build_llm(c.settings)
        self._current: ResilientLLM = self._default
        self._version = ""
        self._next_check = 0.0
        self._lock = threading.Lock()

    def current(self) -> ResilientLLM:
        if self._c.settings.is_mock or time.monotonic() < self._next_check:
            return self._current
        with self._lock:
            self._next_check = time.monotonic() + RECHECK_S
            try:
                _table(self._c.db)
                row = self._c.db.one("SELECT * FROM llm_config WHERE id = 'global'")
                version = row["updated_at"] if row else ""
                if version != self._version:
                    self._current = self._build(row) if row else self._default
                    self._version = version
            except InvalidToken:
                log.error("saved API key cannot be decrypted (JWT secret changed?); save it again in Settings")
            except Exception:  # noqa: BLE001 - keep answering with the model already loaded
                log.exception("could not read the saved LLM settings")
        return self._current

    def _build(self, row: dict[str, Any]) -> ResilientLLM:
        key = _fernet(self._c.settings).decrypt(row["api_key_enc"].encode()).decode()
        llm = make_llm(self._c.settings, row["provider"], row["model"], row["base_url"], key)
        return ResilientLLM([llm], max_retries=self._c.settings.llm_max_retries)

    def refresh(self) -> None:
        self._next_check = 0.0

    def complete(self, messages: list[Any], **kw: Any) -> Any:
        return self.current().complete(messages, **kw)

    def stream(self, messages: list[Any], **kw: Any) -> Any:
        return self.current().stream(messages, **kw)

    def __getattr__(self, item: str) -> Any:  # name, last_model, models, breakers
        return getattr(self.current(), item)


def status(c: Any) -> dict[str, Any]:
    _table(c.db)
    row = c.db.one("SELECT * FROM llm_config WHERE id = 'global'")
    s = c.settings
    return {
        "source": "saved" if row else "environment",
        "provider": row["provider"] if row else s.llm_provider,
        "model": row["model"] if row else s.llm_model,
        "base_url": row["base_url"] if row else "",
        "key_hint": row["key_hint"] if row else "",
        "providers": [{"id": k, "label": v[0], "default_model": v[2]} for k, v in PRESETS.items()],
    }


def save(c: Any, provider: str, api_key: str, model: str = "", base_url: str = "") -> None:
    """Try the key with one short request first; nothing is stored unless the provider answers."""
    if provider not in PRESETS:
        raise ValidationFailed(f"unknown provider {provider!r}")
    api_key, model, base_url = api_key.strip(), model.strip(), base_url.strip().rstrip("/")
    model = model or PRESETS[provider][2]
    base_url = base_url if provider == "custom" else PRESETS[provider][1]
    if not api_key or not model:
        raise ValidationFailed("an API key and a model name are required")
    if provider == "custom" and not base_url.startswith("https://"):
        raise ValidationFailed("the base URL must start with https://")
    try:
        llm = make_llm(c.settings, provider, model, base_url, api_key)
        llm.complete([{"role": "user", "content": "Reply with the word OK."}], max_tokens=500)
    except ProviderError as exc:
        body = (getattr(exc, "details", None) or {}).get("body", "")
        reason = " ".join(f"{exc} {body}".split()).replace(api_key, "***")[:400]
        raise ValidationFailed(f"the provider rejected the test request: {reason}") from None
    _table(c.db)
    with c.db.transaction():
        c.db.execute("DELETE FROM llm_config WHERE id = 'global'")
        c.db.execute(
            "INSERT INTO llm_config (id, provider, model, base_url, api_key_enc, key_hint, updated_at) "
            "VALUES ('global', ?, ?, ?, ?, ?, ?)",
            (
                provider,
                model,
                base_url,
                _fernet(c.settings).encrypt(api_key.encode()).decode(),
                "…" + api_key[-4:] if len(api_key) > 8 else "…",
                datetime.now(UTC).isoformat(),
            ),
        )


def clear(c: Any) -> None:
    _table(c.db)
    c.db.execute("DELETE FROM llm_config WHERE id = 'global'")
