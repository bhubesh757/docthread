"""Server-side chat sessions (course branch 08).

A session belongs to exactly one (tenant_id, user_id). Asking for someone else's session raises NotFound,
not Forbidden, so callers cannot even learn that the id exists.

Backends (DOCTHREAD_SESSION_STORE): sqlite (default, uses the shared c.db; Postgres too via DOCTHREAD_DATABASE_URL),
redis (DOCTHREAD_REDIS_URL, lazy import) and memory (tests, single process).
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from typing import Any, Protocol

from docthread.core.db import Database, dumps, loads
from docthread.core.errors import NotFound
from docthread.core.models import Principal, new_id

TITLE_CHARS = 60
Rows = list[dict[str, Any]]  # alias: the stores define a .list() method that shadows list in class bodies


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _title(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= TITLE_CHARS else text[: TITLE_CHARS - 1].rstrip() + "…"


class SessionStore(Protocol):
    def create(
        self, principal: Principal, title: str = "", session_id: str | None = None
    ) -> dict[str, Any]: ...

    def get(
        self, session_id: str, principal: Principal, include_messages: bool = False
    ) -> dict[str, Any]: ...

    def list(self, principal: Principal) -> Rows: ...

    def delete(self, session_id: str, principal: Principal) -> None: ...

    def append(
        self,
        session_id: str,
        principal: Principal,
        role: str,
        content: str,
        sources: Rows | None = None,
        request_id: str = "",
    ) -> dict[str, Any]: ...

    def messages(self, session_id: str, principal: Principal) -> Rows: ...

    def get_summary(self, session_id: str, principal: Principal) -> tuple[str, int]: ...

    def set_summary(self, session_id: str, principal: Principal, summary: str, upto: int) -> None: ...


# --------------------------------------------------------------------------- SQL (SQLite / Postgres)


class SQLSessionStore:
    def __init__(self, db: Database) -> None:
        self.db = db
        db.executescript("""
        CREATE TABLE IF NOT EXISTS chat_sessions (
            id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, user_id TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            summary TEXT NOT NULL DEFAULT '', summary_upto INTEGER NOT NULL DEFAULT 0,
            message_count INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS ix_chat_sessions_owner ON chat_sessions (tenant_id, user_id, updated_at);
        CREATE TABLE IF NOT EXISTS chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, role TEXT NOT NULL,
            content TEXT NOT NULL, sources TEXT NOT NULL DEFAULT '[]', request_id TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS ix_chat_messages_session ON chat_messages (session_id, id);
        """)

    @staticmethod
    def _public(row: dict[str, Any]) -> dict[str, Any]:
        return {k: row[k] for k in ("id", "title", "created_at", "updated_at", "message_count")}

    def _row(self, session_id: str, principal: Principal) -> dict[str, Any]:
        row = self.db.one(
            "SELECT * FROM chat_sessions WHERE id = ? AND tenant_id = ? AND user_id = ?",
            (session_id, principal.tenant_id, principal.user_id),
        )
        if row is None:
            raise NotFound(f"session {session_id} not found")
        return row

    def create(self, principal: Principal, title: str = "", session_id: str | None = None) -> dict[str, Any]:
        sid, ts = session_id or new_id("ses"), now_iso()
        self.db.execute(
            "INSERT INTO chat_sessions (id, tenant_id, user_id, title, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (sid, principal.tenant_id, principal.user_id, _title(title), ts, ts),
        )
        return self._public(self._row(sid, principal))

    def get(self, session_id: str, principal: Principal, include_messages: bool = False) -> dict[str, Any]:
        out = self._public(self._row(session_id, principal))
        if include_messages:
            out["messages"] = self.messages(session_id, principal)
        return out

    def list(self, principal: Principal) -> Rows:
        rows = self.db.query(
            "SELECT * FROM chat_sessions WHERE tenant_id = ? AND user_id = ? ORDER BY updated_at DESC",
            (principal.tenant_id, principal.user_id),
        )
        return [self._public(r) for r in rows]

    def delete(self, session_id: str, principal: Principal) -> None:
        self._row(session_id, principal)
        with self.db.transaction():
            self.db.execute("DELETE FROM chat_messages WHERE session_id = ?", (session_id,))
            self.db.execute("DELETE FROM chat_sessions WHERE id = ?", (session_id,))

    def append(
        self,
        session_id: str,
        principal: Principal,
        role: str,
        content: str,
        sources: Rows | None = None,
        request_id: str = "",
    ) -> dict[str, Any]:
        row = self._row(session_id, principal)
        ts = now_iso()
        msg = {
            "role": role,
            "content": content,
            "sources": sources or [],
            "request_id": request_id,
            "created_at": ts,
        }
        title = row["title"] or (_title(content) if role == "user" else "")
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO chat_messages (session_id, role, content, sources, request_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (session_id, role, content, dumps(msg["sources"]), request_id, ts),
            )
            self.db.execute(
                "UPDATE chat_sessions SET message_count = message_count + 1, updated_at = ?, title = ? "
                "WHERE id = ?",
                (ts, title, session_id),
            )
        return msg

    def messages(self, session_id: str, principal: Principal) -> Rows:
        self._row(session_id, principal)
        rows = self.db.query(
            "SELECT role, content, sources, request_id, created_at FROM chat_messages "
            "WHERE session_id = ? ORDER BY id",
            (session_id,),
        )
        return [{**r, "sources": loads(r["sources"], [])} for r in rows]

    def get_summary(self, session_id: str, principal: Principal) -> tuple[str, int]:
        row = self._row(session_id, principal)
        return row["summary"] or "", int(row["summary_upto"] or 0)

    def set_summary(self, session_id: str, principal: Principal, summary: str, upto: int) -> None:
        self._row(session_id, principal)
        self.db.execute(
            "UPDATE chat_sessions SET summary = ?, summary_upto = ? WHERE id = ?", (summary, upto, session_id)
        )


# --------------------------------------------------------------------------- in-memory


class MemorySessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()

    def _owned(self, session_id: str, principal: Principal) -> dict[str, Any]:
        s = self._sessions.get(session_id)
        if s is None or (s["tenant_id"], s["user_id"]) != (principal.tenant_id, principal.user_id):
            raise NotFound(f"session {session_id} not found")
        return s

    @staticmethod
    def _public(s: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": s["id"],
            "title": s["title"],
            "created_at": s["created_at"],
            "updated_at": s["updated_at"],
            "message_count": len(s["messages"]),
        }

    def create(self, principal: Principal, title: str = "", session_id: str | None = None) -> dict[str, Any]:
        ts = now_iso()
        s: dict[str, Any] = {
            "id": session_id or new_id("ses"),
            "tenant_id": principal.tenant_id,
            "user_id": principal.user_id,
            "title": _title(title),
            "created_at": ts,
            "updated_at": ts,
            "messages": [],
            "summary": "",
            "upto": 0,
        }
        with self._lock:
            if s["id"] in self._sessions:
                raise ValueError("session id already exists")
            self._sessions[s["id"]] = s
        return self._public(s)

    def get(self, session_id: str, principal: Principal, include_messages: bool = False) -> dict[str, Any]:
        with self._lock:
            s = self._owned(session_id, principal)
            out = self._public(s)
            if include_messages:
                out["messages"] = [dict(m) for m in s["messages"]]
            return out

    def list(self, principal: Principal) -> Rows:
        with self._lock:
            mine = [
                s
                for s in self._sessions.values()
                if (s["tenant_id"], s["user_id"]) == (principal.tenant_id, principal.user_id)
            ]
            return [self._public(s) for s in sorted(mine, key=lambda s: s["updated_at"], reverse=True)]

    def delete(self, session_id: str, principal: Principal) -> None:
        with self._lock:
            self._owned(session_id, principal)
            del self._sessions[session_id]

    def append(
        self,
        session_id: str,
        principal: Principal,
        role: str,
        content: str,
        sources: Rows | None = None,
        request_id: str = "",
    ) -> dict[str, Any]:
        msg = {
            "role": role,
            "content": content,
            "sources": sources or [],
            "request_id": request_id,
            "created_at": now_iso(),
        }
        with self._lock:
            s = self._owned(session_id, principal)
            s["messages"].append(msg)
            s["updated_at"] = msg["created_at"]
            if not s["title"] and role == "user":
                s["title"] = _title(content)
        return dict(msg)

    def messages(self, session_id: str, principal: Principal) -> Rows:
        with self._lock:
            return [dict(m) for m in self._owned(session_id, principal)["messages"]]

    def get_summary(self, session_id: str, principal: Principal) -> tuple[str, int]:
        with self._lock:
            s = self._owned(session_id, principal)
            return s["summary"], s["upto"]

    def set_summary(self, session_id: str, principal: Principal, summary: str, upto: int) -> None:
        with self._lock:
            s = self._owned(session_id, principal)
            s["summary"], s["upto"] = summary, upto


# --------------------------------------------------------------------------- Redis


class RedisSessionStore:
    """Keys: docthread:session:<id> (hash), docthread:session:<id>:messages (list of JSON),
    docthread:sessions:<tenant>:<user> (sorted set by updated time). Optional TTL via DOCTHREAD_SESSION_TTL_S."""

    def __init__(self, client: Any, ttl_s: int | None = None, prefix: str = "docthread") -> None:
        self.r = client
        self.ttl_s = ttl_s
        self.p = prefix

    def _k(self, sid: str) -> str:
        return f"{self.p}:session:{sid}"

    def _idx(self, principal: Principal) -> str:
        return f"{self.p}:sessions:{principal.tenant_id}:{principal.user_id}"

    @staticmethod
    def _s(v: Any) -> str:
        return v.decode() if isinstance(v, bytes) else str(v)

    def _owned(self, sid: str, principal: Principal) -> dict[str, str]:
        raw = self.r.hgetall(self._k(sid))
        h = {self._s(k): self._s(v) for k, v in raw.items()}
        if not h or (h.get("tenant_id"), h.get("user_id")) != (principal.tenant_id, principal.user_id):
            raise NotFound(f"session {sid} not found")
        return h

    def _public(self, sid: str, h: dict[str, str]) -> dict[str, Any]:
        return {
            "id": sid,
            "title": h.get("title", ""),
            "created_at": h["created_at"],
            "updated_at": h["updated_at"],
            "message_count": int(self.r.llen(self._k(sid) + ":messages")),
        }

    def _touch(self, sid: str) -> None:
        if self.ttl_s:
            self.r.expire(self._k(sid), self.ttl_s)
            self.r.expire(self._k(sid) + ":messages", self.ttl_s)

    def create(self, principal: Principal, title: str = "", session_id: str | None = None) -> dict[str, Any]:
        sid, ts = session_id or new_id("ses"), now_iso()
        h = {
            "tenant_id": principal.tenant_id,
            "user_id": principal.user_id,
            "title": _title(title),
            "created_at": ts,
            "updated_at": ts,
            "summary": "",
            "summary_upto": "0",
        }
        self.r.hset(self._k(sid), mapping=h)
        self.r.zadd(self._idx(principal), {sid: datetime.now(UTC).timestamp()})
        self._touch(sid)
        return self._public(sid, h)

    def get(self, session_id: str, principal: Principal, include_messages: bool = False) -> dict[str, Any]:
        out = self._public(session_id, self._owned(session_id, principal))
        if include_messages:
            out["messages"] = self.messages(session_id, principal)
        return out

    def list(self, principal: Principal) -> Rows:
        out = []
        for raw in self.r.zrevrange(self._idx(principal), 0, -1):
            sid = self._s(raw)
            try:
                out.append(self._public(sid, self._owned(sid, principal)))
            except NotFound:  # expired by TTL
                self.r.zrem(self._idx(principal), sid)
        return out

    def delete(self, session_id: str, principal: Principal) -> None:
        self._owned(session_id, principal)
        self.r.delete(self._k(session_id), self._k(session_id) + ":messages")
        self.r.zrem(self._idx(principal), session_id)

    def append(
        self,
        session_id: str,
        principal: Principal,
        role: str,
        content: str,
        sources: Rows | None = None,
        request_id: str = "",
    ) -> dict[str, Any]:
        h = self._owned(session_id, principal)
        msg = {
            "role": role,
            "content": content,
            "sources": sources or [],
            "request_id": request_id,
            "created_at": now_iso(),
        }
        self.r.rpush(self._k(session_id) + ":messages", json.dumps(msg, default=str))
        update = {"updated_at": msg["created_at"]}
        if not h.get("title") and role == "user":
            update["title"] = _title(content)
        self.r.hset(self._k(session_id), mapping=update)
        self.r.zadd(self._idx(principal), {session_id: datetime.now(UTC).timestamp()})
        self._touch(session_id)
        return msg

    def messages(self, session_id: str, principal: Principal) -> Rows:
        self._owned(session_id, principal)
        return [json.loads(self._s(m)) for m in self.r.lrange(self._k(session_id) + ":messages", 0, -1)]

    def get_summary(self, session_id: str, principal: Principal) -> tuple[str, int]:
        h = self._owned(session_id, principal)
        return h.get("summary", ""), int(h.get("summary_upto", "0") or 0)

    def set_summary(self, session_id: str, principal: Principal, summary: str, upto: int) -> None:
        self._owned(session_id, principal)
        self.r.hset(self._k(session_id), mapping={"summary": summary, "summary_upto": str(upto)})


def build_session_store(c: Any) -> SessionStore:
    kind = getattr(c.settings, "session_store", "sqlite")
    if kind == "memory":
        return MemorySessionStore()
    if kind == "redis":
        url = getattr(c.settings, "redis_url", None)
        if not url:
            raise ValueError("DOCTHREAD_SESSION_STORE=redis needs DOCTHREAD_REDIS_URL")
        import redis  # optional extra: pip install 'docthread[redis]'

        return RedisSessionStore(redis.Redis.from_url(url), getattr(c.settings, "session_ttl_s", None))
    return SQLSessionStore(c.db)
