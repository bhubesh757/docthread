from __future__ import annotations

import pytest

from docthread.auth.rbac import (
    PERMISSIONS,
    ROLES,
    can_access_chunk,
    can_grant_role,
    has_permission,
    permission_matrix,
    permissions_for,
    require,
    visible_groups,
)
from docthread.core.errors import Forbidden
from docthread.core.models import Chunk, Principal

# The documented matrix (docs/11-multi-tenant-auth.md). A change here must change the docs too.
EXPECTED = {
    "documents:read": {"owner", "admin", "member", "viewer", "service"},
    "documents:write": {"owner", "admin", "member", "service"},
    "documents:delete": {"owner", "admin"},
    "chat:ask": {"owner", "admin", "member", "viewer", "service"},
    "search:read": {"owner", "admin", "member", "viewer", "service"},
    "sessions:own": {"owner", "admin", "member", "viewer", "service"},
    "users:manage": {"owner", "admin"},
    "keys:manage": {"owner", "admin"},
    "groups:manage": {"owner", "admin"},
    "tenant:manage": {"owner"},
    "eval:run": {"owner", "admin", "service"},
    "admin:read": {"owner", "admin"},
    "audit:read": {"owner", "admin"},
    "feedback:write": {"owner", "admin", "member", "viewer", "service"},
}


@pytest.mark.parametrize("permission", sorted(EXPECTED))
@pytest.mark.parametrize("role", ROLES)
def test_rbac_matrix(role: str, permission: str) -> None:
    assert has_permission(role, permission) == (role in EXPECTED[permission])


def test_every_permission_is_documented_in_test() -> None:
    assert set(PERMISSIONS) == set(EXPECTED)
    assert len(permission_matrix()) == len(PERMISSIONS)


def test_unknown_role_has_nothing() -> None:
    assert permissions_for("superuser") == []
    assert not has_permission("superuser", "chat:ask")


def test_require_raises_forbidden_and_rejects_unknown_permission() -> None:
    viewer = Principal(user_id="u", tenant_id="t", role="viewer")
    require(viewer, "chat:ask")
    with pytest.raises(Forbidden):
        require(viewer, "documents:write")
    with pytest.raises(ValueError):
        require(viewer, "documents:fly")


def test_principal_can_uses_rbac() -> None:
    assert Principal(user_id="u", tenant_id="t", role="admin").can("users:manage")
    assert not Principal(user_id="u", tenant_id="t", role="service").can("users:manage")


def test_role_grant_rules() -> None:
    assert can_grant_role("owner", "admin")
    assert can_grant_role("admin", "member")
    assert not can_grant_role("admin", "owner")
    assert not can_grant_role("member", "admin")
    assert not can_grant_role("member", "service")  # service has eval:run, member does not
    assert can_grant_role("admin", "service")
    assert not can_grant_role("owner", "root")


def _chunk(tenant: str, groups: list[str]) -> Chunk:
    return Chunk(id="c_1", text="x", source="a.md", tenant_id=tenant, groups=groups)


def test_abac_chunk_access() -> None:
    member = Principal(user_id="u", tenant_id="t1", role="member", groups=["field-crew"])
    viewer = Principal(user_id="v", tenant_id="t1", role="viewer", groups=[])
    admin = Principal(user_id="a", tenant_id="t1", role="admin", groups=[])
    assert can_access_chunk(member, _chunk("t1", ["field-crew"]))
    assert can_access_chunk(viewer, _chunk("t1", ["public"]))
    assert not can_access_chunk(viewer, _chunk("t1", ["field-crew"]))
    assert can_access_chunk(admin, _chunk("t1", ["finance"]))
    # tenant isolation beats every role
    assert not can_access_chunk(admin, _chunk("t2", ["public"]))
    assert visible_groups(admin) == ["*"]
    assert visible_groups(member) == ["field-crew", "public"]
