from __future__ import annotations

import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr

from docthread.auth.service import BOOTSTRAP_USER, AuthService, _as_list, _claim, _pick_role, hash_key
from docthread.core.errors import Forbidden, NotFound, Unauthorized, ValidationFailed
from docthread.core.models import Principal
from docthread.observability.metrics import REGISTRY


@pytest.fixture
def auth(c, clock) -> AuthService:
    return AuthService(c, clock=clock)


@pytest.fixture
def tenant(auth):
    t, owner_key = auth.create_tenant("Brightvale", "owner@brightvale.example")
    return t, owner_key, auth.authenticate_api_key(owner_key)


# ------------------------------------------------------------------ tenants and keys


def test_create_tenant_returns_working_owner_key(auth, tenant) -> None:
    t, key, owner = tenant
    assert key.startswith("sk_live_") and len(key) == len("sk_live_") + 32
    assert owner.role == "owner" and owner.tenant_id == t["id"] and owner.auth_method == "api_key"
    assert auth.get_tenant(t["id"])["name"] == "Brightvale"


def test_plaintext_key_is_never_stored(auth, tenant) -> None:
    _, key, _ = tenant
    rows = auth.db.query("SELECT * FROM api_keys")
    assert rows and all(key not in str(r.values()) for r in rows)
    assert rows[0]["key_hash"] == hash_key(key)
    assert rows[0]["prefix"] == key[:12]
    listed = auth.list_api_keys(tenant[2])
    assert "key_hash" not in listed[0]


def test_api_key_auth_updates_last_used(auth, tenant, clock) -> None:
    _, key, owner = tenant
    clock.advance(60)
    auth.authenticate_api_key(key)
    row = auth.db.one("SELECT last_used_at FROM api_keys WHERE user_id = ?", (owner.user_id,))
    assert row["last_used_at"] is not None


@pytest.mark.parametrize("bad", ["", "nope", "sk_live_" + "A" * 32, "sk_live_" + "x" * 200])
def test_bad_keys_rejected(auth, tenant, bad) -> None:
    with pytest.raises(Unauthorized):
        auth.authenticate_api_key(bad)


def test_scope_escalation_refused(auth, tenant) -> None:
    _, _, owner = tenant
    user = auth.create_user(owner, "dev@brightvale.example", "member", ["billing"])
    member = Principal(user_id=user["id"], tenant_id=user["tenant_id"], role="member", groups=["billing"])
    before = REGISTRY.get_sample_value("docthread_auth_failures_total", {"reason": "scope_escalation"}) or 0
    with pytest.raises(Forbidden):
        auth.create_api_key(member, "too strong", role="admin")
    with pytest.raises(Forbidden):
        auth.create_api_key(member, "wrong group", groups=["field-crew"])
    after = REGISTRY.get_sample_value("docthread_auth_failures_total", {"reason": "scope_escalation"})
    assert after == before + 2
    record, key = auth.create_api_key(member, "ok", role="viewer")
    p = auth.authenticate_api_key(key)
    assert p.role == "viewer" and p.groups == ["billing"] and record["prefix"] == key[:12]


def test_service_key_cannot_mint_keys(auth, tenant) -> None:
    _, _, owner = tenant
    _, key = auth.create_api_key(owner, "ingest bot", role="service")
    svc = auth.authenticate_api_key(key)
    assert svc.role == "service"
    with pytest.raises(Forbidden):
        auth.create_api_key(svc, "child")


def test_expired_key(auth, tenant, clock) -> None:
    _, _, owner = tenant
    _, key = auth.create_api_key(owner, "short", expires_in_days=1)
    assert auth.authenticate_api_key(key).role == "owner"
    clock.advance(2 * 86400)
    with pytest.raises(Unauthorized, match="expired"):
        auth.authenticate_api_key(key)
    with pytest.raises(ValidationFailed):
        auth.create_api_key(owner, "bad", expires_in_days=0)


def test_revoked_key(auth, tenant) -> None:
    _, _, owner = tenant
    record, key = auth.create_api_key(owner, "temp")
    auth.revoke_api_key(owner, record["id"])
    with pytest.raises(Unauthorized, match="revoked"):
        auth.authenticate_api_key(key)


def test_disabled_user_loses_access(auth, tenant) -> None:
    _, _, owner = tenant
    user = auth.create_user(owner, "temp@brightvale.example", "member")
    p = Principal(user_id=user["id"], tenant_id=user["tenant_id"], role="member")
    _, key = auth.create_api_key(p, "mine")
    token = auth.issue_jwt(p)
    auth.disable_user(owner, user["id"])
    with pytest.raises(Unauthorized):
        auth.authenticate_api_key(key)
    with pytest.raises(Unauthorized):
        auth.verify_jwt(token)


def test_member_cannot_revoke_others_keys(auth, tenant) -> None:
    _, _, owner = tenant
    record, _ = auth.create_api_key(owner, "owner key 2")
    user = auth.create_user(owner, "m@brightvale.example", "member")
    member = Principal(user_id=user["id"], tenant_id=user["tenant_id"], role="member")
    with pytest.raises(Forbidden):
        auth.revoke_api_key(member, record["id"])
    assert all(k["user_id"] == member.user_id for k in auth.list_api_keys(member))


# ------------------------------------------------------------------ users and groups


def test_user_management_rules(auth, tenant) -> None:
    _, _, owner = tenant
    admin_row = auth.create_user(owner, "Admin@Brightvale.example", "admin", ["ops"])
    assert admin_row["email"] == "admin@brightvale.example" and admin_row["groups"] == ["ops"]
    admin = Principal(user_id=admin_row["id"], tenant_id=admin_row["tenant_id"], role="admin")
    with pytest.raises(Forbidden):
        auth.create_user(admin, "boss@brightvale.example", "owner")
    with pytest.raises(ValidationFailed):
        auth.create_user(owner, "admin@brightvale.example", "member")  # duplicate
    with pytest.raises(ValidationFailed):
        auth.create_user(owner, "not-an-email", "member")
    with pytest.raises(Forbidden):
        auth.update_user(admin, owner.user_id, role="member")  # admin cannot touch an owner
    with pytest.raises(ValidationFailed):
        auth.update_user(owner, owner.user_id, role="admin")  # last owner stays
    updated = auth.update_user(owner, admin_row["id"], groups=["ops", "field-crew"])
    assert updated["groups"] == ["field-crew", "ops"]
    names = {g["name"] for g in auth.list_groups(owner)}
    assert {"ops", "field-crew"} <= names
    assert len(auth.list_users(owner)) == 2


def test_groups(auth, tenant) -> None:
    _, _, owner = tenant
    g = auth.create_group(owner, "Finance", "money people")
    assert g["name"] == "finance"
    with pytest.raises(ValidationFailed):
        auth.create_group(owner, "finance")
    with pytest.raises(ValidationFailed):
        auth.create_group(owner, "bad name!")
    viewer = Principal(user_id="v", tenant_id=owner.tenant_id, role="viewer")
    with pytest.raises(Forbidden):
        auth.create_group(viewer, "x")


def test_tenant_isolation(auth, tenant) -> None:
    _, _, owner1 = tenant
    _, key2 = auth.create_tenant("Other Co", "o@other.example")
    owner2 = auth.authenticate_api_key(key2)
    user = auth.create_user(owner1, "only-t1@brightvale.example", "member")
    with pytest.raises(NotFound):
        auth.get_user(owner2, user["id"])
    assert all(u["tenant_id"] == owner2.tenant_id for u in auth.list_users(owner2))


def test_audit_rows(auth, tenant) -> None:
    _, _, owner = tenant
    auth.create_user(owner, "a1@brightvale.example", "member")
    auth.create_api_key(owner, "k")
    actions = [r["action"] for r in auth.list_audit(owner)]
    assert {"tenant.create", "user.create", "api_key.create"} <= set(actions)
    row = auth.list_audit(owner, action="user.create")[0]
    assert row["details"]["email"] == "a1@brightvale.example" and row["request_id"].startswith("req_")
    with pytest.raises(Forbidden):
        auth.list_audit(Principal(user_id="m", tenant_id=owner.tenant_id, role="member"))


def test_tenant_settings(auth, tenant) -> None:
    _, _, owner = tenant
    t = auth.update_tenant_settings(owner, {"daily_token_budget": 500})
    assert t["settings"]["daily_token_budget"] == 500


# ------------------------------------------------------------------ JWT


def test_jwt_round_trip_and_claims(auth, tenant) -> None:
    _, _, owner = tenant
    body = auth.token_response(owner)
    assert body["token_type"] == "bearer" and body["expires_in"] == 900
    claims = jwt.decode(body["access_token"], options={"verify_signature": False})
    assert claims["iss"] == "docthread" and claims["aud"] == "docthread-api" and claims["tid"] == owner.tenant_id
    assert {"sub", "role", "groups", "iat", "exp", "jti"} <= set(claims)
    p = auth.verify_jwt(body["access_token"])
    assert p.user_id == owner.user_id and p.auth_method == "jwt" and p.role == "owner"


def test_jwt_expired(auth, tenant, clock) -> None:
    _, _, owner = tenant
    clock.advance(-10_000)
    token = auth.issue_jwt(owner)
    with pytest.raises(Unauthorized, match="expired"):
        auth.verify_jwt(token)


def test_jwt_tampered_and_wrong_audience(auth, tenant) -> None:
    _, _, owner = tenant
    token = auth.issue_jwt(owner)
    head, payload, sig = token.split(".")
    forged = jwt.encode(
        {**jwt.decode(token, options={"verify_signature": False}), "role": "owner", "tid": "t_x"},
        "wrong-secret-wrong-secret-wrong-secret",
        algorithm="HS256",
    )
    with pytest.raises(Unauthorized):
        auth.verify_jwt(forged)
    with pytest.raises(Unauthorized):
        auth.verify_jwt(f"{head}.{forged.split('.')[1]}.{sig}")
    secret = auth.settings.jwt_secret.get_secret_value()
    now = int(time.time())
    other_aud = jwt.encode(
        {
            "sub": "u",
            "tid": "t",
            "role": "owner",
            "iat": now,
            "exp": now + 60,
            "iss": "docthread",
            "aud": "someone-else",
        },
        secret,
        algorithm="HS256",
    )
    with pytest.raises(Unauthorized):
        auth.verify_jwt(other_aud)
    none_alg = jwt.encode(
        {
            "sub": "u",
            "tid": "t",
            "role": "owner",
            "iat": now,
            "exp": now + 60,
            "iss": "docthread",
            "aud": "docthread-api",
        },
        None,
        algorithm="none",
    )
    with pytest.raises(Unauthorized):
        auth.verify_jwt(none_alg)


def test_prod_refuses_default_secret(make, tmp_path) -> None:
    c = make(tmp_path, env="prod")
    auth = AuthService(c)
    with pytest.raises(Exception, match="JWT_SECRET"):
        auth.issue_jwt(Principal(user_id="u", tenant_id="t"))


# ------------------------------------------------------------------ authenticate() entry point


def test_authenticate_paths(auth, tenant) -> None:
    _, key, owner = tenant
    assert auth.authenticate(None, key).auth_method == "api_key"
    assert auth.authenticate(f"Bearer {key}").auth_method == "api_key"
    assert auth.authenticate(f"Bearer {auth.issue_jwt(owner)}").auth_method == "jwt"
    for header in (None, "Basic abc", "Bearer ", "Bearer not.a.jwt"):
        with pytest.raises(Unauthorized):
            auth.authenticate(header)
    assert auth.me(owner)["permissions"] and "tenant:manage" in auth.me(owner)["permissions"]


def test_auth_disabled_gives_dev_principal(make, tmp_path) -> None:
    auth = AuthService(make(tmp_path, auth_enabled=False))
    p = auth.authenticate(None, None)
    assert p.tenant_id == "default" and p.role == "owner" and p.auth_method == "anonymous"


def test_bootstrap_key(make, tmp_path) -> None:
    key = "sk_live_" + "b" * 32
    c = make(tmp_path, bootstrap_admin_key=key)
    auth = AuthService(c)
    owner = auth.ensure_bootstrap()
    assert owner is not None and owner.user_id == BOOTSTRAP_USER
    auth.ensure_bootstrap()  # idempotent
    p = auth.authenticate(f"Bearer {key}")
    assert p.tenant_id == "default" and auth.is_platform_admin(p)
    assert len(auth.db.query("SELECT id FROM api_keys WHERE name = 'bootstrap'")) == 1
    # rotate: the old value stops working
    c.settings.bootstrap_admin_key = SecretStr("sk_live_" + "c" * 32)
    auth.ensure_bootstrap()
    with pytest.raises(Unauthorized):
        auth.authenticate_api_key(key)
    assert auth.authenticate_api_key("sk_live_" + "c" * 32).role == "owner"
    tenant_owner = auth.authenticate_api_key(auth.create_tenant("New", "n@new.example")[1])
    assert not auth.is_platform_admin(tenant_owner)


def test_no_bootstrap_without_setting(auth) -> None:
    assert auth.ensure_bootstrap() is None


# ------------------------------------------------------------------ OIDC


class FakeJWKS:
    def __init__(self, public_key) -> None:
        self.public_key = public_key

    def get_signing_key_from_jwt(self, token):
        class Key:
            key = self.public_key

        return Key()


@pytest.fixture
def rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def oidc(make, tmp_path, rsa_key):
    c = make(
        tmp_path,
        oidc_issuer="https://idp.example/realms/docthread",
        oidc_audience="docthread-api",
        oidc_jwks_url="https://idp.example/realms/docthread/protocol/openid-connect/certs",
    )
    return AuthService(c, jwks_client=FakeJWKS(rsa_key.public_key()))


def _idp_token(key, **claims) -> str:
    now = int(time.time())
    base = {
        "iss": "https://idp.example/realms/docthread",
        "aud": "docthread-api",
        "sub": "idp-123",
        "iat": now,
        "exp": now + 300,
        "email": "Priya@Brightvale.example",
        "groups": ["/field-crew", "billing"],
        "docthread_role": ["offline_access", "docthread-admin"],
    }
    base.update(claims)
    return jwt.encode(base, key, algorithm="RS256", headers={"kid": "k1"})


def test_oidc_provisions_user_just_in_time(oidc, rsa_key) -> None:
    p = oidc.authenticate(f"Bearer {_idp_token(rsa_key)}")
    assert p.auth_method == "oidc" and p.tenant_id == "default" and p.role == "admin"
    assert sorted(p.groups) == ["billing", "field-crew"]
    row = oidc.db.one("SELECT * FROM users WHERE email = 'priya@brightvale.example'")
    assert row["auth_source"] == "oidc" and row["external_id"] == "idp-123"
    # second login: IdP is the source of truth for role and groups
    p2 = oidc.verify_oidc(_idp_token(rsa_key, groups=["billing"], docthread_role="viewer"))
    assert p2.user_id == p.user_id and p2.role == "viewer" and p2.groups == ["billing"]


def test_oidc_rejections(oidc, rsa_key) -> None:
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = int(time.time())
    bad = [
        _idp_token(other),  # signed by someone else
        _idp_token(rsa_key, iss="https://evil.example"),
        _idp_token(rsa_key, aud="another-app"),
        _idp_token(rsa_key, iat=now - 4000, exp=now - 3000),
        _idp_token(rsa_key, tid="t_unknown"),
        _idp_token(rsa_key, email=None, preferred_username=None),
    ]
    for token in bad:
        with pytest.raises(Unauthorized):
            oidc.verify_oidc(token)


def test_oidc_disabled_user_and_unconfigured(oidc, rsa_key, auth) -> None:
    p = oidc.verify_oidc(_idp_token(rsa_key))
    oidc.db.execute("UPDATE users SET disabled = 1 WHERE id = ?", (p.user_id,))
    with pytest.raises(Unauthorized):
        oidc.verify_oidc(_idp_token(rsa_key))
    with pytest.raises(Unauthorized):
        auth.verify_oidc("anything")


def test_claim_helpers() -> None:
    claims = {"realm_access": {"roles": ["docthread-member", "uma_authorization"]}, "groups": "a, b"}
    assert _claim(claims, "realm_access.roles") == ["docthread-member", "uma_authorization"]
    assert _claim(claims, "missing.path") is None
    assert _as_list("a, b") == ["a", "b"] and _as_list(None) == []
    assert _pick_role(["docthread:viewer", "docthread_admin"], "member") == "admin"
    assert _pick_role([], "member") == "member" and _pick_role([], "root") == "viewer"
