"""Role-based (RBAC) and attribute-based (ABAC) access control (course branch 11).

RBAC answers "may this role do this kind of thing?" with a fixed permission table.
ABAC answers "may this person see this particular chunk?" from attributes: tenant and groups.
The full table is in docs/11-multi-tenant-auth.md; keep the two in step.
"""

from __future__ import annotations

from typing import Any

from docthread.core.errors import Forbidden

# Every permission the platform knows. Routers call require(principal, "<permission>").
PERMISSIONS: dict[str, str] = {
    "documents:read": "List documents and read their chunks",
    "documents:write": "Upload, reindex and update documents",
    "documents:delete": "Delete documents from every index",
    "chat:ask": "Ask questions (chat endpoint, MCP ask tool)",
    "search:read": "Run raw searches",
    "sessions:own": "Create, read and delete your own chat sessions",
    "users:manage": "Create, change and disable users",
    "keys:manage": "List and revoke every API key in the tenant",
    "groups:manage": "Create and change groups",
    "tenant:manage": "Change tenant settings and budgets",
    "eval:run": "Run evaluation datasets",
    "admin:read": "Read the admin dashboard (usage, costs, stats)",
    "audit:read": "Read the audit log",
    "feedback:write": "Send thumbs up / down feedback",
}

_VIEWER = {"documents:read", "chat:ask", "search:read", "sessions:own", "feedback:write"}
_MEMBER = _VIEWER | {"documents:write"}
_ADMIN = _MEMBER | {
    "documents:delete",
    "users:manage",
    "keys:manage",
    "groups:manage",
    "eval:run",
    "admin:read",
    "audit:read",
}
_OWNER = _ADMIN | {"tenant:manage"}
# Machine keys (CI jobs, ingestion bots, the MCP server): read, write and ask, but never manage people.
_SERVICE = _MEMBER | {"eval:run"}

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "owner": frozenset(_OWNER),
    "admin": frozenset(_ADMIN),
    "member": frozenset(_MEMBER),
    "viewer": frozenset(_VIEWER),
    "service": frozenset(_SERVICE),
}

# Higher number = more power. Used to stop people handing out more power than they hold.
ROLE_RANK: dict[str, int] = {"viewer": 1, "member": 2, "service": 2, "admin": 3, "owner": 4}
ROLES: tuple[str, ...] = ("owner", "admin", "member", "viewer", "service")
HUMAN_ROLES: tuple[str, ...] = ("owner", "admin", "member", "viewer")
ALL_GROUPS_ROLES: frozenset[str] = frozenset({"owner", "admin"})


def has_permission(role: str, permission: str) -> bool:
    """True when the role's permission set contains the permission. Unknown roles have none."""
    return permission in ROLE_PERMISSIONS.get(role, frozenset())


def permissions_for(role: str) -> list[str]:
    return sorted(ROLE_PERMISSIONS.get(role, frozenset()))


def require(principal: Any, permission: str) -> None:
    """Raise Forbidden unless the principal's role grants the permission."""
    if permission not in PERMISSIONS:
        raise ValueError(f"unknown permission {permission!r}")
    if not has_permission(principal.role, permission):
        raise Forbidden(
            f"role '{principal.role}' lacks permission '{permission}'",
            details={"permission": permission, "role": principal.role},
        )


def can_grant_role(granter_role: str, target_role: str) -> bool:
    """A role may hand out a role only if every permission of that role is one it holds itself."""
    if target_role not in ROLE_PERMISSIONS:
        return False
    return ROLE_PERMISSIONS[target_role] <= ROLE_PERMISSIONS.get(granter_role, frozenset())


def sees_all_groups(principal: Any) -> bool:
    return principal.role in ALL_GROUPS_ROLES


def visible_groups(principal: Any) -> list[str]:
    """Groups whose chunks the principal may read. ["*"] means every group in its own tenant."""
    if sees_all_groups(principal):
        return ["*"]
    return sorted(set(principal.groups) | {"public"})


def can_access_chunk(principal: Any, chunk: Any) -> bool:
    """ABAC rule: same tenant AND (group overlap, or "public", or an admin/owner of that tenant)."""
    if chunk.tenant_id != principal.tenant_id:
        return False
    if sees_all_groups(principal):
        return True
    chunk_groups = set(chunk.groups or ["public"])
    return bool(chunk_groups & set(visible_groups(principal)))


def require_same_tenant(principal: Any, tenant_id: str) -> None:
    if principal.tenant_id != tenant_id:
        # 404-style wording on purpose: never confirm that another tenant's object exists.
        raise Forbidden("not found in your tenant")


def permission_matrix() -> list[dict[str, Any]]:
    """Rows for docs and the admin UI: one per permission, a bool per role."""
    return [
        {"permission": p, "description": d, **{r: has_permission(r, p) for r in ROLES}}
        for p, d in PERMISSIONS.items()
    ]
