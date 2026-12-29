"""Tenants, users, groups, API keys, JWTs, OIDC and the audit log (course branch 11).

Storage is the shared relational database (c.db). API keys are never stored in plain text:
only a SHA-256 hash and a short display prefix. Every admin action writes an audit row.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt

from docthread.auth.rbac import HUMAN_ROLES, ROLE_RANK, can_grant_role, permissions_for, require
from docthread.core.db import dumps, loads
from docthread.core.errors import DocThreadError, Forbidden, NotFound, Unauthorized, ValidationFailed
from docthread.core.models import Principal, new_id
from docthread.observability.context import current_request_id
from docthread.observability.metrics import AUTH_FAILURES

KEY_PREFIX = "sk_live_"
DISPLAY_PREFIX_LEN = len(KEY_PREFIX) + 4
DEFAULT_TENANT = "default"
BOOTSTRAP_USER = "u_bootstrap"
_DEFAULT_SECRET = "change-me-in-prod-please-32-bytes-min"  # noqa: S105 - the known weak default we refuse in prod

SCHEMA = """
CREATE TABLE IF NOT EXISTS tenants (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, settings TEXT, disabled INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, email TEXT NOT NULL, role TEXT NOT NULL,
  disabled INTEGER NOT NULL DEFAULT 0, auth_source TEXT NOT NULL DEFAULT 'local', external_id TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE (tenant_id, email));
CREATE TABLE IF NOT EXISTS groups (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, name TEXT NOT NULL, description TEXT,
  created_at TEXT NOT NULL, UNIQUE (tenant_id, name));
CREATE TABLE IF NOT EXISTS user_groups (
  user_id TEXT NOT NULL, tenant_id TEXT NOT NULL, group_name TEXT NOT NULL,
  PRIMARY KEY (user_id, group_name));
CREATE TABLE IF NOT EXISTS api_keys (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, user_id TEXT NOT NULL, name TEXT NOT NULL,
  prefix TEXT NOT NULL, key_hash TEXT NOT NULL UNIQUE, role TEXT NOT NULL, groups TEXT,
  created_at TEXT NOT NULL, expires_at TEXT, last_used_at TEXT, revoked_at TEXT);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT NOT NULL, user_id TEXT NOT NULL, action TEXT NOT NULL,
  target TEXT, details TEXT, request_id TEXT, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_users_tenant ON users (tenant_id);
CREATE INDEX IF NOT EXISTS ix_keys_tenant ON api_keys (tenant_id);
CREATE INDEX IF NOT EXISTS ix_audit_tenant ON audit_log (tenant_id, created_at);
"""


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def generate_key() -> str:
    """sk_live_ + 32 url-safe random characters (24 random bytes, about 192 bits)."""
    return KEY_PREFIX + secrets.token_urlsafe(24)


def _norm_email(email: str) -> str:
    email = (email or "").strip().lower()
    if "@" not in email or len(email) > 254:
        raise ValidationFailed("a valid email is required", details={"email": email})
    return email


def _get(settings: Any, name: str, default: Any) -> Any:
    value = getattr(settings, name, default)
    return default if value is None else value


def _secret(value: Any) -> str | None:
    if value is None:
        return None
    return value.get_secret_value() if hasattr(value, "get_secret_value") else str(value)


class AuthService:
    """All identity logic in one place. The API, MCP server and CLI call this; they never touch the tables."""

    def __init__(self, c: Any, *, clock: Any = time.time, jwks_client: Any = None) -> None:
        self.c = c
        self.db = c.db
        self.settings = c.settings
        self.clock = clock
        self._jwks_client = jwks_client
        self.db.executescript(SCHEMA)

    # ------------------------------------------------------------------ time helpers
    def _now(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), tz=UTC)

    def _iso(self, dt: datetime | None = None) -> str:
        return (dt or self._now()).isoformat()

    # ------------------------------------------------------------------ audit
    def audit(
        self, principal: Principal, action: str, target: str = "", details: dict[str, Any] | None = None
    ) -> None:
        self.db.execute(
            "INSERT INTO audit_log (tenant_id, user_id, action, target, details, request_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                principal.tenant_id,
                principal.user_id,
                action,
                target,
                dumps(details or {}),
                current_request_id(),
                self._iso(),
            ),
        )

    def list_audit(
        self, principal: Principal, limit: int = 100, offset: int = 0, action: str | None = None
    ) -> list[dict[str, Any]]:
        require(principal, "audit:read")
        sql = "SELECT * FROM audit_log WHERE tenant_id = ?"
        params: list[Any] = [principal.tenant_id]
        if action:
            sql += " AND action = ?"
            params.append(action)
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        rows = self.db.query(sql, [*params, max(1, min(limit, 1000)), max(0, offset)])
        for r in rows:
            r["details"] = loads(r.get("details"), {})
        return rows

    # ------------------------------------------------------------------ tenants
    def create_tenant(
        self, name: str, admin_email: str, *, tenant_id: str | None = None, actor: Principal | None = None
    ) -> tuple[dict[str, Any], str]:
        """Create a tenant, its owner user and the owner's first API key (returned once, in plain text)."""
        name = (name or "").strip()
        if not name:
            raise ValidationFailed("tenant name is required")
        tid = tenant_id or new_id("t")
        if self.db.one("SELECT id FROM tenants WHERE id = ?", (tid,)):
            raise ValidationFailed(f"tenant {tid} already exists")
        now = self._iso()
        self.db.execute(
            "INSERT INTO tenants (id, name, settings, created_at) VALUES (?, ?, ?, ?)",
            (tid, name, dumps({}), now),
        )
        owner = self._insert_user(tid, _norm_email(admin_email), "owner", [])
        owner_p = self._principal_for_user(owner, "internal")
        _, key = self._insert_key(owner_p, "owner key", "owner", [], None)
        self.audit(actor or owner_p, "tenant.create", tid, {"name": name, "owner": owner["email"]})
        return self.get_tenant(tid), key

    def get_tenant(self, tenant_id: str) -> dict[str, Any]:
        row = self.db.one("SELECT * FROM tenants WHERE id = ?", (tenant_id,))
        if not row:
            raise NotFound(f"tenant {tenant_id} not found")
        row["settings"] = loads(row.get("settings"), {})
        row["disabled"] = bool(row["disabled"])
        return row

    def update_tenant_settings(self, principal: Principal, settings: dict[str, Any]) -> dict[str, Any]:
        require(principal, "tenant:manage")
        current = self.get_tenant(principal.tenant_id)["settings"]
        current.update(settings)
        self.db.execute("UPDATE tenants SET settings = ? WHERE id = ?", (dumps(current), principal.tenant_id))
        self.audit(principal, "tenant.settings", principal.tenant_id, {"keys": sorted(settings)})
        return self.get_tenant(principal.tenant_id)

    def _ensure_tenant(self, tenant_id: str, name: str | None = None) -> None:
        if not self.db.one("SELECT id FROM tenants WHERE id = ?", (tenant_id,)):
            self.db.execute(
                "INSERT INTO tenants (id, name, settings, created_at) VALUES (?, ?, ?, ?)",
                (tenant_id, name or tenant_id, dumps({}), self._iso()),
            )

    # ------------------------------------------------------------------ groups
    def _ensure_groups(self, tenant_id: str, names: list[str]) -> None:
        for g in names:
            if g == "public":
                continue
            if not self.db.one("SELECT id FROM groups WHERE tenant_id = ? AND name = ?", (tenant_id, g)):
                self.db.execute(
                    "INSERT INTO groups (id, tenant_id, name, description, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (new_id("g"), tenant_id, g, "", self._iso()),
                )

    def create_group(self, principal: Principal, name: str, description: str = "") -> dict[str, Any]:
        require(principal, "groups:manage")
        name = _clean_group(name)
        if self.db.one("SELECT id FROM groups WHERE tenant_id = ? AND name = ?", (principal.tenant_id, name)):
            raise ValidationFailed(f"group {name} already exists")
        gid = new_id("g")
        self.db.execute(
            "INSERT INTO groups (id, tenant_id, name, description, created_at) VALUES (?, ?, ?, ?, ?)",
            (gid, principal.tenant_id, name, description, self._iso()),
        )
        self.audit(principal, "group.create", name, {"description": description})
        return self._group(gid)

    def _group(self, gid: str) -> dict[str, Any]:
        row = self.db.one("SELECT * FROM groups WHERE id = ?", (gid,))
        if not row:
            raise NotFound("group not found")
        row["members"] = len(
            self.db.query(
                "SELECT user_id FROM user_groups WHERE tenant_id = ? AND group_name = ?",
                (row["tenant_id"], row["name"]),
            )
        )
        return row

    def list_groups(self, principal: Principal) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id FROM groups WHERE tenant_id = ? ORDER BY name", (principal.tenant_id,)
        )
        return [self._group(r["id"]) for r in rows]

    # ------------------------------------------------------------------ users
    def _insert_user(
        self,
        tenant_id: str,
        email: str,
        role: str,
        groups: list[str],
        *,
        auth_source: str = "local",
        external_id: str | None = None,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        if role not in HUMAN_ROLES:
            raise ValidationFailed(f"unknown role {role!r}", details={"allowed": list(HUMAN_ROLES)})
        if self.db.one("SELECT id FROM users WHERE tenant_id = ? AND email = ?", (tenant_id, email)):
            raise ValidationFailed(f"user {email} already exists in this tenant")
        uid = user_id or new_id("u")
        now = self._iso()
        self.db.execute(
            "INSERT INTO users (id, tenant_id, email, role, auth_source, external_id, created_at, "
            "updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (uid, tenant_id, email, role, auth_source, external_id, now, now),
        )
        self._set_groups(tenant_id, uid, groups)
        return self.get_user_row(uid)

    def _set_groups(self, tenant_id: str, user_id: str, groups: list[str]) -> None:
        clean = sorted({_clean_group(g) for g in groups} - {"public"})
        self._ensure_groups(tenant_id, clean)
        self.db.execute("DELETE FROM user_groups WHERE user_id = ?", (user_id,))
        for g in clean:
            self.db.execute(
                "INSERT INTO user_groups (user_id, tenant_id, group_name) VALUES (?, ?, ?)",
                (user_id, tenant_id, g),
            )

    def get_user_row(self, user_id: str) -> dict[str, Any]:
        row = self.db.one("SELECT * FROM users WHERE id = ?", (user_id,))
        if not row:
            raise NotFound("user not found")
        row["disabled"] = bool(row["disabled"])
        row["groups"] = [
            r["group_name"]
            for r in self.db.query(
                "SELECT group_name FROM user_groups WHERE user_id = ? ORDER BY group_name", (user_id,)
            )
        ]
        return row

    def get_user(self, principal: Principal, user_id: str) -> dict[str, Any]:
        row = self.get_user_row(user_id)
        if row["tenant_id"] != principal.tenant_id:
            raise NotFound("user not found")
        if row["id"] != principal.user_id:
            require(principal, "users:manage")
        return row

    def create_user(
        self, principal: Principal, email: str, role: str = "member", groups: list[str] | None = None
    ) -> dict[str, Any]:
        require(principal, "users:manage")
        if not can_grant_role(principal.role, role):
            raise Forbidden(f"a {principal.role} cannot create a {role}")
        user = self._insert_user(principal.tenant_id, _norm_email(email), role, groups or [])
        self.audit(
            principal,
            "user.create",
            user["id"],
            {"email": user["email"], "role": role, "groups": user["groups"]},
        )
        return user

    def list_users(self, principal: Principal, include_disabled: bool = True) -> list[dict[str, Any]]:
        require(principal, "users:manage")
        sql = "SELECT id FROM users WHERE tenant_id = ?" + ("" if include_disabled else " AND disabled = 0")
        return [
            self.get_user_row(r["id"]) for r in self.db.query(sql + " ORDER BY email", (principal.tenant_id,))
        ]

    def update_user(
        self,
        principal: Principal,
        user_id: str,
        *,
        role: str | None = None,
        groups: list[str] | None = None,
        disabled: bool | None = None,
    ) -> dict[str, Any]:
        require(principal, "users:manage")
        user = self.get_user(principal, user_id)
        if not can_grant_role(principal.role, user["role"]):
            raise Forbidden(f"a {principal.role} cannot change a {user['role']}")
        if role is not None and not can_grant_role(principal.role, role):
            raise Forbidden(f"a {principal.role} cannot grant {role}")
        losing_owner = user["role"] == "owner" and ((role is not None and role != "owner") or disabled)
        if losing_owner and self._active_owner_count(principal.tenant_id) <= 1:
            raise ValidationFailed("a tenant must keep at least one active owner")
        changes: dict[str, Any] = {}
        if role is not None and role != user["role"]:
            if role not in HUMAN_ROLES:
                raise ValidationFailed(f"unknown role {role!r}")
            self.db.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
            changes["role"] = [user["role"], role]
        if groups is not None:
            self._set_groups(principal.tenant_id, user_id, groups)
            changes["groups"] = sorted(set(groups) - {"public"})
        if disabled is not None and bool(disabled) != user["disabled"]:
            self.db.execute("UPDATE users SET disabled = ? WHERE id = ?", (1 if disabled else 0, user_id))
            changes["disabled"] = bool(disabled)
            if disabled:
                self._revoke_user_keys(user_id)
        self.db.execute("UPDATE users SET updated_at = ? WHERE id = ?", (self._iso(), user_id))
        self.audit(principal, "user.update", user_id, changes)
        return self.get_user_row(user_id)

    def disable_user(self, principal: Principal, user_id: str) -> dict[str, Any]:
        """DELETE /v1/users/{id} is a soft delete: user disabled, their keys revoked, audit rows kept."""
        return self.update_user(principal, user_id, disabled=True)

    def _active_owner_count(self, tenant_id: str) -> int:
        return len(
            self.db.query(
                "SELECT id FROM users WHERE tenant_id = ? AND role = 'owner' AND disabled = 0", (tenant_id,)
            )
        )

    def _revoke_user_keys(self, user_id: str) -> None:
        self.db.execute(
            "UPDATE api_keys SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
            (self._iso(), user_id),
        )

    def _principal_for_user(self, user: dict[str, Any], method: str) -> Principal:
        return Principal(
            user_id=user["id"],
            tenant_id=user["tenant_id"],
            role=user["role"],
            groups=list(user.get("groups") or []),
            auth_method=method,
        )  # type: ignore[arg-type]

    # ------------------------------------------------------------------ API keys
    def _insert_key(
        self,
        owner: Principal,
        name: str,
        role: str,
        groups: list[str],
        expires_at: str | None,
        plaintext: str | None = None,
    ) -> tuple[dict[str, Any], str]:
        key = plaintext or generate_key()
        kid = new_id("key")
        self.db.execute(
            "INSERT INTO api_keys (id, tenant_id, user_id, name, prefix, key_hash, role, groups, created_at, "
            "expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                kid,
                owner.tenant_id,
                owner.user_id,
                name,
                key[:DISPLAY_PREFIX_LEN],
                hash_key(key),
                role,
                dumps(sorted(set(groups))),
                self._iso(),
                expires_at,
            ),
        )
        return self._key_record(kid), key

    def _key_record(self, kid: str) -> dict[str, Any]:
        row = self.db.one("SELECT * FROM api_keys WHERE id = ?", (kid,))
        if not row:
            raise NotFound("api key not found")
        row.pop("key_hash", None)
        row["groups"] = loads(row.get("groups"), [])
        return row

    def create_api_key(
        self,
        principal: Principal,
        name: str,
        role: str | None = None,
        groups: list[str] | None = None,
        expires_in_days: int | None = None,
    ) -> tuple[dict, str]:
        """Create a key for the caller. Its role and groups are capped at the caller's own (no escalation)."""
        if principal.role == "service":
            raise Forbidden("service keys cannot create keys")
        name = (name or "").strip() or "api key"
        role = role or principal.role
        if role not in ROLE_RANK:
            raise ValidationFailed(f"unknown role {role!r}")
        if not can_grant_role(principal.role, role):
            AUTH_FAILURES.labels("scope_escalation").inc()
            raise Forbidden(f"a {principal.role} cannot create a {role} key")
        requested = sorted(set(groups if groups is not None else principal.groups) - {"public"})
        if principal.role not in ("owner", "admin") and not set(requested) <= set(principal.groups):
            AUTH_FAILURES.labels("scope_escalation").inc()
            raise Forbidden("a key cannot have groups its creator does not have")
        expires_at = None
        if expires_in_days is not None:
            if expires_in_days <= 0 or expires_in_days > 3650:
                raise ValidationFailed("expires_in_days must be between 1 and 3650")
            expires_at = self._iso(self._now() + timedelta(days=expires_in_days))
        record, key = self._insert_key(principal, name, role, requested, expires_at)
        self.audit(
            principal,
            "api_key.create",
            record["id"],
            {"name": name, "role": role, "groups": requested, "expires_at": expires_at},
        )
        return record, key

    def list_api_keys(self, principal: Principal) -> list[dict[str, Any]]:
        """Your own keys; everyone's in the tenant with keys:manage. Never returns hashes."""
        if principal.can("keys:manage"):
            rows = self.db.query(
                "SELECT id FROM api_keys WHERE tenant_id = ? ORDER BY created_at DESC", (principal.tenant_id,)
            )
        else:
            rows = self.db.query(
                "SELECT id FROM api_keys WHERE tenant_id = ? AND user_id = ? ORDER BY created_at DESC",
                (principal.tenant_id, principal.user_id),
            )
        return [self._key_record(r["id"]) for r in rows]

    def revoke_api_key(self, principal: Principal, key_id: str) -> None:
        row = self.db.one(
            "SELECT * FROM api_keys WHERE id = ? AND tenant_id = ?", (key_id, principal.tenant_id)
        )
        if not row:
            raise NotFound("api key not found")
        if row["user_id"] != principal.user_id:
            require(principal, "keys:manage")
        self.db.execute(
            "UPDATE api_keys SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL", (self._iso(), key_id)
        )
        self.audit(principal, "api_key.revoke", key_id, {"name": row["name"]})

    def authenticate_api_key(self, key: str) -> Principal:
        if not key or not key.startswith(KEY_PREFIX) or len(key) > 128:
            raise self._fail("malformed_key", "invalid API key")
        digest = hash_key(key)
        row = self.db.one("SELECT * FROM api_keys WHERE key_hash = ?", (digest,))
        # The lookup is by hash, so timing never depends on how much of a real key matched;
        # compare_digest is a second, constant-time check against the stored value.
        if not row or not hmac.compare_digest(row["key_hash"], digest):
            raise self._fail("unknown_key", "invalid API key")
        if row["revoked_at"]:
            raise self._fail("revoked_key", "API key revoked")
        if row["expires_at"] and row["expires_at"] <= self._iso():
            raise self._fail("expired_key", "API key expired")
        user = self.db.one("SELECT * FROM users WHERE id = ?", (row["user_id"],))
        if not user or user["disabled"]:
            raise self._fail("disabled_user", "user disabled")
        tenant = self.db.one("SELECT disabled FROM tenants WHERE id = ?", (row["tenant_id"],))
        if not tenant or tenant["disabled"]:
            raise self._fail("disabled_tenant", "tenant disabled")
        self.db.execute("UPDATE api_keys SET last_used_at = ? WHERE id = ?", (self._iso(), row["id"]))
        groups = loads(row.get("groups"), [])
        return Principal(
            user_id=row["user_id"],
            tenant_id=row["tenant_id"],
            role=row["role"],
            groups=groups,
            auth_method="api_key",
        )

    # ------------------------------------------------------------------ DocThread JWT
    def _jwt_secret(self) -> str:
        secret = _secret(self.settings.jwt_secret) or ""
        if self.settings.env == "prod" and (secret == _DEFAULT_SECRET or len(secret) < 32):
            raise DocThreadError("DOCTHREAD_JWT_SECRET must be set to a random value of 32+ characters in prod")
        return secret

    def issue_jwt(self, principal: Principal) -> str:
        now = int(self.clock())
        claims = {
            "sub": principal.user_id,
            "tid": principal.tenant_id,
            "role": principal.role,
            "groups": list(principal.groups),
            "iat": now,
            "nbf": now,
            "exp": now + int(self.settings.jwt_ttl_s),
            "iss": "docthread",
            "aud": "docthread-api",
            "jti": uuid.uuid4().hex,
        }
        return jwt.encode(claims, self._jwt_secret(), algorithm=self.settings.jwt_algorithm)

    def token_response(self, principal: Principal) -> dict[str, Any]:
        """Body of POST /v1/auth/token."""
        return {
            "access_token": self.issue_jwt(principal),
            "token_type": "bearer",
            "expires_in": int(self.settings.jwt_ttl_s),
        }

    def verify_jwt(self, token: str) -> Principal:
        try:
            claims = jwt.decode(
                token,
                self._jwt_secret(),
                algorithms=[self.settings.jwt_algorithm],
                audience="docthread-api",
                issuer="docthread",
                options={"require": ["exp", "iat", "sub", "tid", "iss", "aud"]},
                leeway=5,
            )
        except jwt.ExpiredSignatureError as exc:
            raise self._fail("expired_jwt", "token expired") from exc
        except jwt.InvalidTokenError as exc:
            raise self._fail("invalid_jwt", "invalid token") from exc
        user = self.db.one("SELECT disabled, role FROM users WHERE id = ?", (claims["sub"],))
        if user and user["disabled"]:
            raise self._fail("disabled_user", "user disabled")
        role = claims.get("role", "viewer")
        if role not in ROLE_RANK:
            raise self._fail("invalid_jwt", "invalid token")
        return Principal(
            user_id=claims["sub"],
            tenant_id=claims["tid"],
            role=role,
            groups=list(claims.get("groups") or []),
            auth_method="jwt",
        )

    # ---------------------------------------------------- OIDC (Keycloak, Entra ID, Okta, Google)
    @property
    def oidc_enabled(self) -> bool:
        return bool(self.settings.oidc_jwks_url and self.settings.oidc_issuer)

    def _jwks(self) -> Any:
        if self._jwks_client is None:
            self._jwks_client = jwt.PyJWKClient(self.settings.oidc_jwks_url, cache_keys=True, lifespan=3600)
        return self._jwks_client

    def verify_oidc(self, token: str) -> Principal:
        """Verify an IdP access token with the IdP's public keys, then provision the user just in time."""
        if not self.oidc_enabled:
            raise self._fail("oidc_disabled", "OIDC is not configured")
        try:
            signing_key = self._jwks().get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256", "RS384", "RS512", "ES256", "PS256"],
                audience=self.settings.oidc_audience,
                issuer=self.settings.oidc_issuer,
                options={
                    "require": ["exp", "iat", "iss", "sub"],
                    "verify_aud": bool(self.settings.oidc_audience),
                },
                leeway=30,
            )
        except jwt.ExpiredSignatureError as exc:
            raise self._fail("expired_oidc", "token expired") from exc
        except (jwt.InvalidTokenError, jwt.PyJWKClientError) as exc:
            raise self._fail("invalid_oidc", "invalid token") from exc
        return self._provision_oidc(claims)

    def _provision_oidc(self, claims: dict[str, Any]) -> Principal:
        s = self.settings
        email = claims.get("email") or claims.get("preferred_username") or claims.get("upn")
        if not email:
            raise self._fail("oidc_no_email", "token has no email claim")
        email = _norm_email(str(email))
        tenant_id = str(
            _claim(claims, _get(s, "oidc_tenant_claim", "tid"))
            or _get(s, "oidc_default_tenant", DEFAULT_TENANT)
        )
        if not self.db.one("SELECT id FROM tenants WHERE id = ?", (tenant_id,)):
            if tenant_id != DEFAULT_TENANT and not _get(s, "oidc_auto_create_tenant", False):
                raise self._fail("oidc_unknown_tenant", "tenant not registered")
            self._ensure_tenant(tenant_id)
        groups = _as_list(_claim(claims, _get(s, "oidc_groups_claim", "groups")))
        role = _pick_role(
            _as_list(_claim(claims, _get(s, "oidc_role_claim", "docthread_role"))),
            _get(s, "oidc_default_role", "member"),
        )
        row = self.db.one(
            "SELECT id, disabled FROM users WHERE tenant_id = ? AND email = ?", (tenant_id, email)
        )
        if row and row["disabled"]:
            raise self._fail("disabled_user", "user disabled")
        if row:  # the IdP is the source of truth for role and groups
            self.db.execute(
                "UPDATE users SET role = ?, external_id = ?, updated_at = ? WHERE id = ?",
                (role, claims["sub"], self._iso(), row["id"]),
            )
            self._set_groups(tenant_id, row["id"], groups)
            user = self.get_user_row(row["id"])
        else:
            user = self._insert_user(
                tenant_id, email, role, groups, auth_source="oidc", external_id=claims["sub"]
            )
            self.audit(
                self._principal_for_user(user, "oidc"),
                "user.provision",
                user["id"],
                {"email": email, "role": role, "source": "oidc"},
            )
        return self._principal_for_user(user, "oidc")

    # ------------------------------------------------------------------ one entry point for the API
    def authenticate(
        self, authorization_header: str | None = None, x_api_key: str | None = None
    ) -> Principal:
        """API key first, then a DocThread JWT, then an OIDC token. Raises Unauthorized."""
        if not self.settings.auth_enabled:
            return self.dev_principal()
        if x_api_key:
            return self.authenticate_api_key(x_api_key.strip())
        if not authorization_header:
            raise self._fail("missing", "missing credentials")
        scheme, _, token = authorization_header.strip().partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            raise self._fail("bad_scheme", "use 'Authorization: Bearer <token>'")
        if token.startswith(KEY_PREFIX):
            return self.authenticate_api_key(token)
        if _looks_like_docthread_jwt(token) or not self.oidc_enabled:
            return self.verify_jwt(token)
        return self.verify_oidc(token)

    def me(self, principal: Principal) -> dict[str, Any]:
        """Body of GET /v1/auth/me."""
        return {
            "user_id": principal.user_id,
            "tenant_id": principal.tenant_id,
            "role": principal.role,
            "groups": list(principal.groups),
            "auth_method": principal.auth_method,
            "permissions": permissions_for(principal.role),
        }

    # ------------------------------------------------------------------ bootstrap and dev mode
    def ensure_bootstrap(self) -> Principal | None:
        """With DOCTHREAD_BOOTSTRAP_ADMIN_KEY set, make sure that key works as the owner of tenant "default"."""
        key = _secret(self.settings.bootstrap_admin_key)
        if not key:
            return None
        if not key.startswith(KEY_PREFIX) or len(key) < len(KEY_PREFIX) + 24:
            raise ValidationFailed(
                "DOCTHREAD_BOOTSTRAP_ADMIN_KEY must look like sk_live_ followed by 24+ characters"
            )
        self._ensure_tenant(DEFAULT_TENANT, "Default")
        if not self.db.one("SELECT id FROM users WHERE id = ?", (BOOTSTRAP_USER,)):
            email = _get(self.settings, "bootstrap_admin_email", "admin@docthread.local")
            self._insert_user(DEFAULT_TENANT, _norm_email(email), "owner", [], user_id=BOOTSTRAP_USER)
        owner = self._principal_for_user(self.get_user_row(BOOTSTRAP_USER), "internal")
        digest = hash_key(key)
        if not self.db.one("SELECT id FROM api_keys WHERE key_hash = ?", (digest,)):
            # Rotated bootstrap key: retire the old one so only the configured value works.
            self.db.execute(
                "UPDATE api_keys SET revoked_at = ? WHERE user_id = ? AND name = 'bootstrap' "
                "AND revoked_at IS NULL",
                (self._iso(), BOOTSTRAP_USER),
            )
            self._insert_key(owner, "bootstrap", "owner", [], None, plaintext=key)
            self.audit(owner, "bootstrap.key", "api_key", {"prefix": key[:DISPLAY_PREFIX_LEN]})
        return owner

    def is_platform_admin(self, principal: Principal) -> bool:
        """Only the bootstrap owner may create new tenants (POST /v1/tenants)."""
        return (
            principal.user_id == BOOTSTRAP_USER
            and principal.tenant_id == DEFAULT_TENANT
            and principal.role == "owner"
        )

    @staticmethod
    def dev_principal() -> Principal:
        """Used when DOCTHREAD_AUTH_ENABLED=false (local demos only)."""
        return Principal(
            user_id="u_dev",
            tenant_id=DEFAULT_TENANT,
            role="owner",
            groups=["public"],
            auth_method="anonymous",
        )

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _fail(reason: str, message: str) -> Unauthorized:
        AUTH_FAILURES.labels(reason).inc()
        return Unauthorized(message, details={"reason": reason})


def _clean_group(name: str) -> str:
    g = (name or "").strip().lower()
    if not g or len(g) > 64 or not all(ch.isalnum() or ch in "-_." for ch in g):
        raise ValidationFailed(
            f"invalid group name {name!r}", details={"rule": "1-64 chars of a-z 0-9 - _ ."}
        )
    return g


def _claim(claims: dict[str, Any], path: str) -> Any:
    """Read a claim by name or dotted path, e.g. 'realm_access.roles' for Keycloak."""
    if path in claims:
        return claims[path]
    node: Any = claims
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [v for v in (p.strip() for p in value.replace(",", " ").split()) if v]
    return [str(v).strip("/") for v in value if v]


def _pick_role(values: list[str], default: str) -> str:
    """Highest DocThread role named in the IdP claim; accepts 'admin' or prefixed forms like 'docthread-admin'."""
    found = []
    for v in values:
        name = v.lower().removeprefix("docthread-").removeprefix("docthread_").removeprefix("docthread:")
        if name in HUMAN_ROLES:
            found.append(name)
    if not found:
        return default if default in HUMAN_ROLES else "viewer"
    return max(found, key=lambda r: ROLE_RANK[r])


def _looks_like_docthread_jwt(token: str) -> bool:
    try:
        claims = jwt.decode(token, options={"verify_signature": False})
    except jwt.InvalidTokenError:
        return False
    return claims.get("iss") == "docthread"
