"""Conversation memory (course branch 08): what the model sees of earlier turns.

- Short-term: the most recent turns that fit DOCTHREAD_HISTORY_TOKEN_BUDGET, newest first.
- Summary:    older turns are summarised with prompt summarize@v1; the summary is cached on the session
              and only extended when more turns fall out of the window.
- Rewrite:    a follow-up like "what about for SEV2?" becomes a standalone search query (prompt rewrite@v1).
- Long-term:  user facts ("I work in the North region") in table user_facts, added and deleted explicitly.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from docthread.core.errors import NotFound, ValidationFailed
from docthread.core.models import Principal, Usage, new_id
from docthread.core.text import count_tokens, truncate_to_tokens
from docthread.memory.store import now_iso
from docthread.retrieval.llmcall import call_json, call_text
from docthread.retrieval.transforms import format_history

_MARKERS = re.compile(r"\s*\[[a-z]_[0-9a-f]{6,}\]")
MAX_FACT_CHARS = 300
MAX_FACTS = 50


def clean(text: str) -> str:
    """Drop citation markers like [c_1a2b3c] so history costs fewer tokens."""
    return _MARKERS.sub("", text).strip()


@dataclass
class MemoryContext:
    text: str
    turns: list[dict[str, str]]
    summary: str = ""
    usage: Usage | None = None


class ConversationMemory:
    def __init__(self, c: Any) -> None:
        self.c = c
        c.db.executescript("""
        CREATE TABLE IF NOT EXISTS user_facts (
            id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, user_id TEXT NOT NULL, fact TEXT NOT NULL,
            created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS ix_user_facts_owner ON user_facts (tenant_id, user_id);
        """)

    @property
    def budget(self) -> int:
        return int(getattr(self.c.settings, "history_token_budget", 1200))

    # ------------------------------------------------------------------ short-term + summary
    def load(self, session_id: str | None, principal: Principal) -> MemoryContext:
        """Recent turns within budget plus a summary of everything older."""
        if not session_id:
            return self._with_facts(MemoryContext("", []), principal)
        msgs = self.c.sessions.messages(session_id, principal)
        recent_budget = int(self.budget * 0.7)
        cut, used = len(msgs), 0
        for i in range(len(msgs) - 1, -1, -1):
            cost = count_tokens(clean(msgs[i]["content"])) + 4
            if used + cost > recent_budget:
                break
            used, cut = used + cost, i
        turns = [{"role": m["role"], "content": clean(m["content"])} for m in msgs[cut:]]
        summary, usage = self._summary(session_id, principal, msgs[:cut]) if cut else ("", Usage())
        lines = [f"Summary of earlier conversation: {summary}"] if summary else []
        lines += [f"{t['role'].capitalize()}: {t['content']}" for t in turns]
        return self._with_facts(MemoryContext("\n".join(lines), turns, summary, usage), principal)

    def context(self, session_id: str | None, principal: Principal) -> tuple[str, list[dict[str, str]]]:
        """(history_text for prompts, history_list of recent turns)."""
        mc = self.load(session_id, principal)
        return mc.text, mc.turns

    def _summary(
        self, session_id: str, principal: Principal, older: list[dict[str, Any]]
    ) -> tuple[str, Usage]:
        cached, upto = self.c.sessions.get_summary(session_id, principal)
        if cached and upto >= len(older):
            return cached, Usage()
        new_part = older[upto:] if cached else older
        text = "\n".join(f"{m['role']}: {clean(m['content'])}" for m in new_part)
        if cached:
            text = f"Earlier summary: {cached}\n{text}"
        text = truncate_to_tokens(text, max(200, self.budget * 3))
        out, usage = call_text(self.c, "summarize@v1", "summarize", {"text": text})
        summary = truncate_to_tokens((out or cached or "").strip(), max(50, int(self.budget * 0.3)))
        if summary:
            self.c.sessions.set_summary(session_id, principal, summary, len(older))
        return summary, usage

    # ------------------------------------------------------------------ follow-up rewrite
    def standalone(self, question: str, turns: list[dict[str, str]]) -> tuple[str, Usage]:
        """Rewrite a follow-up into a standalone query. No history -> unchanged, no LLM call."""
        if not turns:
            return question, Usage()
        data, usage = call_json(
            self.c,
            "rewrite@v1",
            "rewrite",
            {"question": question, "history": turns},
            history=format_history(turns),
        )
        query = str((data or {}).get("query") or "").strip()
        return (query or question), usage

    # ------------------------------------------------------------------ long-term facts
    def _with_facts(self, mc: MemoryContext, principal: Principal) -> MemoryContext:
        facts = self.list_facts(principal)
        if facts:
            known = "Known facts about the user: " + "; ".join(f["fact"] for f in facts[:10])
            mc.text = f"{known}\n{mc.text}".strip()
        return mc

    def add_fact(self, principal: Principal, fact: str) -> dict[str, Any]:
        fact = " ".join(fact.split())
        if not fact or len(fact) > MAX_FACT_CHARS:
            raise ValidationFailed(f"a fact must be 1-{MAX_FACT_CHARS} characters")
        if len(self.list_facts(principal)) >= MAX_FACTS:
            raise ValidationFailed(f"at most {MAX_FACTS} facts per user")
        row = {"id": new_id("fact"), "fact": fact, "created_at": now_iso()}
        self.c.db.execute(
            "INSERT INTO user_facts (id, tenant_id, user_id, fact, created_at) VALUES (?, ?, ?, ?, ?)",
            (row["id"], principal.tenant_id, principal.user_id, fact, row["created_at"]),
        )
        return row

    def list_facts(self, principal: Principal) -> list[dict[str, Any]]:
        return self.c.db.query(
            "SELECT id, fact, created_at FROM user_facts WHERE tenant_id = ? AND user_id = ? "
            "ORDER BY created_at",
            (principal.tenant_id, principal.user_id),
        )

    def delete_fact(self, principal: Principal, fact_id: str) -> None:
        n = self.c.db.execute(
            "DELETE FROM user_facts WHERE id = ? AND tenant_id = ? AND user_id = ?",
            (fact_id, principal.tenant_id, principal.user_id),
        )
        if not n:
            raise NotFound(f"fact {fact_id} not found")
