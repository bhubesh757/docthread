"""Daily token and cost budgets per tenant (course branch 15).

check()  runs before the LLM is called and raises BudgetExceeded (HTTP 429) once today's tokens or
         dollars reach the limit. The limit resets at 00:00 UTC.
record() adds one answer's usage to today's row.
Limits come from DOCTHREAD_TENANT_DAILY_TOKEN_BUDGET / DOCTHREAD_TENANT_DAILY_COST_USD, and a tenant owner can
override them in the tenant settings ({"daily_token_budget": ..., "daily_cost_usd": ...}).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from docthread.core.db import loads
from docthread.core.errors import BudgetExceeded
from docthread.core.models import Principal
from docthread.observability.metrics import RATE_LIMITED

SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_daily (
  tenant_id TEXT NOT NULL, day TEXT NOT NULL, tokens INTEGER NOT NULL DEFAULT 0,
  cost_usd REAL NOT NULL DEFAULT 0, requests INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (tenant_id, day));
"""


def _get(usage: Any, name: str) -> Any:
    return usage.get(name, 0) if isinstance(usage, dict) else getattr(usage, name, 0)


class BudgetManager:
    """BudgetPort implementation."""

    def __init__(self, c: Any, *, clock: Callable[[], float] = time.time) -> None:
        self.c = c
        self.db = c.db
        self.clock = clock
        self.db.executescript(SCHEMA)

    def _today(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), tz=UTC)

    def limits(self, tenant_id: str) -> dict[str, float]:
        s = self.c.settings
        out = {
            "daily_token_budget": float(s.tenant_daily_token_budget),
            "daily_cost_usd": float(s.tenant_daily_cost_usd),
        }
        try:
            row = self.db.one("SELECT settings FROM tenants WHERE id = ?", (tenant_id,))
        except Exception:  # noqa: BLE001 - tenants table belongs to auth and may not exist yet
            row = None
        overrides = loads(row["settings"], {}) if row else {}
        for name in out:
            if isinstance(overrides.get(name), int | float):
                out[name] = float(overrides[name])
        return out

    def today(self, tenant_id: str) -> dict[str, Any]:
        day = self._today().date().isoformat()
        row = self.db.one(
            "SELECT tokens, cost_usd, requests FROM usage_daily WHERE tenant_id = ? AND day = ?",
            (tenant_id, day),
        )
        return {
            "day": day,
            "tokens": int(row["tokens"]) if row else 0,
            "cost_usd": round(float(row["cost_usd"]), 6) if row else 0.0,
            "requests": int(row["requests"]) if row else 0,
        }

    def check(self, principal: Principal) -> None:
        used = self.today(principal.tenant_id)
        lim = self.limits(principal.tenant_id)
        over = []
        if lim["daily_token_budget"] > 0 and used["tokens"] >= lim["daily_token_budget"]:
            over.append("tokens")
        if lim["daily_cost_usd"] > 0 and used["cost_usd"] >= lim["daily_cost_usd"]:
            over.append("cost")
        if not over:
            return
        now = self._today()
        midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        RATE_LIMITED.labels("budget").inc()
        raise BudgetExceeded(
            f"daily {' and '.join(over)} budget for this tenant is spent; resets at 00:00 UTC",
            retry_after_s=max(1, int((midnight - now).total_seconds())),
            details={"used": used, "limits": lim},
        )

    def record(self, principal: Principal, usage: Any) -> None:
        tokens = int(_get(usage, "prompt_tokens") or 0) + int(_get(usage, "completion_tokens") or 0)
        cost = float(_get(usage, "cost_usd") or 0.0)
        day = self._today().date().isoformat()
        self.db.execute(
            "INSERT INTO usage_daily (tenant_id, day, tokens, cost_usd, requests) VALUES (?, ?, ?, ?, 1) "
            "ON CONFLICT (tenant_id, day) DO UPDATE SET tokens = usage_daily.tokens + excluded.tokens, "
            "cost_usd = usage_daily.cost_usd + excluded.cost_usd, requests = usage_daily.requests + 1",
            (principal.tenant_id, day, tokens, cost),
        )

    def usage_summary(self, tenant_id: str, days: int = 14) -> dict[str, Any]:
        """Last `days` days, oldest first, zero-filled, plus today's share of the limits (admin dashboard)."""
        days = max(1, min(days, 366))
        end = self._today().date()
        start = end - timedelta(days=days - 1)
        rows = {
            r["day"]: r
            for r in self.db.query(
                "SELECT day, tokens, cost_usd, requests FROM usage_daily WHERE tenant_id = ? AND day >= ? "
                "ORDER BY day",
                (tenant_id, start.isoformat()),
            )
        }
        by_day = []
        for i in range(days):
            d = (start + timedelta(days=i)).isoformat()
            r = rows.get(d)
            by_day.append(
                {
                    "day": d,
                    "tokens": int(r["tokens"]) if r else 0,
                    "cost_usd": round(float(r["cost_usd"]), 6) if r else 0.0,
                    "requests": int(r["requests"]) if r else 0,
                }
            )
        today, lim = by_day[-1], self.limits(tenant_id)
        return {
            "tenant_id": tenant_id,
            "limits": lim,
            "today": today,
            "today_share": {
                "tokens": round(today["tokens"] / lim["daily_token_budget"], 4)
                if lim["daily_token_budget"]
                else 0.0,
                "cost": round(today["cost_usd"] / lim["daily_cost_usd"], 4) if lim["daily_cost_usd"] else 0.0,
            },
            "totals": {
                "tokens": sum(d["tokens"] for d in by_day),
                "cost_usd": round(sum(d["cost_usd"] for d in by_day), 6),
                "requests": sum(d["requests"] for d in by_day),
            },
            "guard_blocks_24h": self._guard_blocks_24h(tenant_id),
            "by_day": by_day,
        }

    def _guard_blocks_24h(self, tenant_id: str) -> int:
        """Blocked questions in the last 24 hours, from the guardrails' guard_events table."""
        try:
            row = self.db.one(
                "SELECT COUNT(*) AS n FROM guard_events "
                "WHERE tenant_id = ? AND action = 'block' AND created_at >= ?",
                (tenant_id, self.clock() - 86400),
            )
        except Exception:  # noqa: BLE001 - table belongs to the guardrails and may not exist yet
            return 0
        return int(row["n"]) if row else 0
