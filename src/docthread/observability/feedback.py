"""Thumbs up / down on answers, joined to the answer by request_id (course branch 16)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from docthread.core.errors import ValidationFailed
from docthread.core.models import Principal, new_id
from docthread.observability.metrics import FEEDBACK

_SCHEMA = """
CREATE TABLE IF NOT EXISTS feedback (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    rating TEXT NOT NULL,
    comment TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_feedback_tenant ON feedback (tenant_id, created_at);
"""
RATINGS = ("up", "down")
MAX_COMMENT = 2000


class FeedbackStore:
    def __init__(self, c: Any) -> None:
        self.db = c.db
        self.db.executescript(_SCHEMA)

    def record(
        self, principal: Principal, request_id: str, rating: str, comment: str | None = None
    ) -> dict[str, Any]:
        if rating not in RATINGS:
            raise ValidationFailed("rating must be 'up' or 'down'", details={"rating": rating})
        if not request_id:
            raise ValidationFailed("request_id is required")
        row = {
            "id": new_id("fb"),
            "tenant_id": principal.tenant_id,
            "user_id": principal.user_id,
            "request_id": request_id,
            "rating": rating,
            "comment": (comment or "")[:MAX_COMMENT] or None,
            "created_at": datetime.now(UTC).isoformat(),
        }
        self.db.execute(
            "INSERT INTO feedback (id, tenant_id, user_id, request_id, rating, comment, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            list(row.values()),
        )
        FEEDBACK.labels(rating).inc()
        return row

    def counts(self, tenant_id: str) -> dict[str, int]:
        rows = self.db.query(
            "SELECT rating, COUNT(*) AS n FROM feedback WHERE tenant_id = ? GROUP BY rating", [tenant_id]
        )
        out = dict.fromkeys(RATINGS, 0)
        out.update({r["rating"]: int(r["n"]) for r in rows})
        return out

    def list(self, tenant_id: str, limit: int = 50) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT * FROM feedback WHERE tenant_id = ? ORDER BY created_at DESC LIMIT ?",
            [tenant_id, int(limit)],
        )
