# 11 - Multi-tenant auth: tenants, users, groups, API keys, JWT, OIDC, RBAC and ABAC

DocThread serves many companies (tenants) from one deployment, and every request is tied to a `Principal`
(who is calling, from which tenant, with which role and groups) before any document is searched.

## Where this sits

```mermaid
flowchart LR
    C[client: web app / SDK / MCP] -->|Authorization: Bearer ... or X-API-Key| A[c.auth.authenticate]
    A -->|sk_live_...| K[authenticate_api_key<br/>SHA-256 lookup]
    A -->|DocThread JWT iss=docthread| J[verify_jwt<br/>HS256, aud, exp]
    A -->|IdP token| O[verify_oidc<br/>JWKS + JIT user]
    K --> P[Principal<br/>tenant, role, groups]
    J --> P
    O --> P
    P --> R[rbac.require<br/>role -> permission]
    R --> F[c.search_filter<br/>tenant + groups ABAC]
    F --> S[(vector store + BM25)]
    A -.-> AU[(audit_log)]
```

## Why

- **Tenants** keep one company's documents invisible to every other company, even though they share the same
  database and vector store. A bug here is a data breach, so the rule lives in one place and is tested.
- **RBAC (role-based access control)** answers "may a viewer upload documents?" with a fixed table. It is easy
  to read, easy to audit, and the same in the API, the MCP server and the CLI.
- **ABAC (attribute-based access control)** answers "may this person read this chunk?" from attributes on both
  sides: the chunk's `tenant_id` and `groups`, the person's tenant and groups. Roles alone cannot express
  "only the field crew sees the field-crew safety standard".
- **API keys** are for machines and the SDK; **JWTs** are short-lived tokens for the browser; **OIDC** lets a
  company sign in with its own identity provider (Keycloak, Entra ID, Okta, Google) instead of DocThread passwords.
- **Audit log**: when something goes wrong, "who created that admin key, and when?" must have an answer.

## How it works in DocThread

### 1. Roles and permissions (`src/docthread/auth/rbac.py`)

Roles, from most to least powerful: `owner` > `admin` > `member` > `viewer`, plus `service` for machine keys.

| Permission | What it allows | owner | admin | member | viewer | service |
|---|---|---|---|---|---|---|
| `documents:read` | List documents and read their chunks | yes | yes | yes | yes | yes |
| `documents:write` | Upload, reindex and update documents | yes | yes | yes | - | yes |
| `documents:delete` | Delete documents from every index | yes | yes | - | - | - |
| `chat:ask` | Ask questions (chat endpoint, MCP ask tool) | yes | yes | yes | yes | yes |
| `search:read` | Run raw searches | yes | yes | yes | yes | yes |
| `sessions:own` | Create, read and delete your own chat sessions | yes | yes | yes | yes | yes |
| `users:manage` | Create, change and disable users | yes | yes | - | - | - |
| `keys:manage` | List and revoke every API key in the tenant | yes | yes | - | - | - |
| `groups:manage` | Create and change groups | yes | yes | - | - | - |
| `tenant:manage` | Change tenant settings and budgets | yes | - | - | - | - |
| `eval:run` | Run evaluation datasets | yes | yes | - | - | yes |
| `admin:read` | Read the admin dashboard (usage, costs, stats) | yes | yes | - | - | - |
| `audit:read` | Read the audit log | yes | yes | - | - | - |
| `feedback:write` | Send thumbs up / down feedback | yes | yes | yes | yes | yes |

- `has_permission(role, permission)`, `permissions_for(role)` and `require(principal, permission)` (raises
  `Forbidden`, HTTP 403) are the three functions routers use. `Principal.can("users:manage")` calls the same table.
- `can_grant_role(granter, target)` is the anti-escalation rule: you may hand out a role only if **every**
  permission of that role is one you hold. So an admin cannot create an owner, and a member cannot create a
  `service` key (service has `eval:run`, which a member lacks).
- The test `tests/unit/auth/test_auth_rbac.py::EXPECTED` holds this same table. Change both together.

### 2. ABAC: who sees which chunk

`can_access_chunk(principal, chunk)` is the rule, and `visible_groups(principal)` feeds the search filter:

1. The chunk's `tenant_id` must equal the principal's `tenant_id`. No role overrides this.
2. Owners and admins see every group in **their own** tenant (`visible_groups` returns `["*"]`).
3. Everyone else sees chunks whose groups intersect their groups plus `"public"`.

Ingestion stamps `groups` on every chunk (the sample `field-crew-safety.md` is in group `field-crew`), and the
container's `c.search_filter(principal)` turns these rules into a `SearchFilter` that every vector store and the
BM25 index apply **inside** the search, so filtered-out chunks are never even scored.

### 3. Tenants, users, groups (`src/docthread/auth/service.py`, class `AuthService`)

`AuthService(c)` creates its tables in `c.db` on start: `tenants`, `users`, `groups`, `user_groups`,
`api_keys`, `audit_log`.

1. `create_tenant(name, admin_email) -> (tenant, owner_key)` makes the tenant, an `owner` user and that owner's
   first API key. The key is returned once, in plain text; DocThread cannot show it again.
2. `create_user(principal, email, role, groups)` needs `users:manage` and `can_grant_role`. Emails are
   lower-cased; unknown groups are created on the fly.
3. `update_user(principal, user_id, role=, groups=, disabled=)` and `disable_user(...)` (the soft delete behind
   `DELETE /v1/users/{id}`). Disabling a user revokes all their keys. The last active owner cannot be demoted or
   disabled, so a tenant can never lock itself out.
4. `create_group`, `list_groups`, `list_users`, `get_user`, `update_tenant_settings` (budgets, see doc 15).

### 4. API keys

1. `create_api_key(principal, name, role=None, groups=None, expires_in_days=None) -> (record, plaintext)`.
   The key is `sk_live_` + 32 random URL-safe characters from `secrets.token_urlsafe(24)` (192 bits).
2. Only `sha256(key)` is stored (`key_hash`), plus the first 12 characters (`prefix`, e.g. `sk_live_QnYS`) so
   people can tell their keys apart. A database leak does not leak usable keys.
3. The key's role and groups are capped at the creator's (`scope_escalation` is counted in
   `docthread_auth_failures_total`). Service keys cannot create keys.
4. `authenticate_api_key(key)` looks the hash up (so timing does not depend on how many characters of a real key
   an attacker guessed), double-checks with `hmac.compare_digest`, then checks revoked, expired, user disabled and
   tenant disabled, and updates `last_used_at`.
5. `revoke_api_key(principal, key_id)`: your own keys always; anyone's in the tenant with `keys:manage`.

### 5. DocThread JWTs (browser sessions)

`POST /v1/auth/token {"api_key": ...}` calls `token_response(principal)`, which calls `issue_jwt(principal)`.
Claims: `sub` (user id), `tid` (tenant), `role`, `groups`, `iat`, `nbf`, `exp` (now + `DOCTHREAD_JWT_TTL_S`),
`iss="docthread"`, `aud="docthread-api"`, `jti` (unique id). `verify_jwt(token)` checks the signature with
`DOCTHREAD_JWT_SECRET`, the algorithm allow-list, issuer, audience and expiry, and rejects tokens of disabled users.
In `env=prod`, DocThread refuses to sign or verify with the default secret or one shorter than 32 characters.

### 6. OIDC single sign-on

When `DOCTHREAD_OIDC_ISSUER` and `DOCTHREAD_OIDC_JWKS_URL` are set, `verify_oidc(token)`:

1. Fetches the identity provider's public keys with PyJWT's `PyJWKClient` (cached for an hour) and picks the key
   named in the token header (`kid`).
2. Verifies the RS256/ES256 signature, `iss` == `DOCTHREAD_OIDC_ISSUER`, `aud` == `DOCTHREAD_OIDC_AUDIENCE` and `exp`.
3. Maps claims: email from `email` (or `preferred_username` / `upn`), groups from the claim named by
   `DOCTHREAD_OIDC_GROUPS_CLAIM` (default `groups`), role from `DOCTHREAD_OIDC_ROLE_CLAIM` (default `docthread_role`; values
   like `admin`, `docthread-admin`, `docthread:admin` all work; the highest wins), tenant from `DOCTHREAD_OIDC_TENANT_CLAIM`
   (default `tid`). Dotted paths work, for example `realm_access.roles` for Keycloak.
4. Just-in-time provisioning: first login creates the user (`auth_source='oidc'`); later logins update role and
   groups from the IdP, which is the source of truth. Unknown tenants are refused unless
   `DOCTHREAD_OIDC_AUTO_CREATE_TENANT=true`.

### 7. One entry point: `authenticate(authorization_header, x_api_key)`

Order: `X-API-Key`, then `Bearer sk_live_...` (API key), then a Bearer token whose unverified `iss` is `docthread`
(DocThread JWT), then OIDC. Anything else raises `Unauthorized` (HTTP 401) and increments
`docthread_auth_failures_total{reason}`. `me(principal)` builds the body of `GET /v1/auth/me` including
`permissions`. With `DOCTHREAD_AUTH_ENABLED=false`, `dev_principal()` (tenant `default`, role owner) is returned:
for laptops only.

### 8. Bootstrap and audit

- `ensure_bootstrap()`: when `DOCTHREAD_BOOTSTRAP_ADMIN_KEY` is set, creates tenant `default`, user `u_bootstrap`
  (owner) and stores that key's hash, so a fresh install can log in. Changing the setting revokes the old value.
  `is_platform_admin(principal)` is true only for this owner; `POST /v1/tenants` should require it.
- `audit(principal, action, target, details)` writes `audit_log` rows with the request id. Actions written today:
  `tenant.create`, `tenant.settings`, `user.create`, `user.update`, `user.provision`, `group.create`,
  `api_key.create`, `api_key.revoke`, `bootstrap.key`. `list_audit(principal, limit, offset, action)` needs
  `audit:read`.

## Configuration

| Setting | Default | Meaning |
|---|---|---|
| `DOCTHREAD_AUTH_ENABLED` | `true` | `false` turns auth off (local demos only) |
| `DOCTHREAD_JWT_SECRET` | weak placeholder | HMAC secret for DocThread JWTs; 32+ random characters, required in prod |
| `DOCTHREAD_JWT_ALGORITHM` | `HS256` | JWT signing algorithm |
| `DOCTHREAD_JWT_TTL_S` | `900` | Token lifetime in seconds |
| `DOCTHREAD_BOOTSTRAP_ADMIN_KEY` | unset | `sk_live_...` key for the first owner of tenant `default` |
| `DOCTHREAD_BOOTSTRAP_ADMIN_EMAIL` | `admin@docthread.local` | Email of that owner (proposed setting) |
| `DOCTHREAD_OIDC_ISSUER` | unset | Expected `iss` of IdP tokens |
| `DOCTHREAD_OIDC_AUDIENCE` | unset | Expected `aud` (the client id or API audience) |
| `DOCTHREAD_OIDC_JWKS_URL` | unset | URL of the IdP's public keys |
| `DOCTHREAD_OIDC_GROUPS_CLAIM` | `groups` | Claim (or dotted path) holding groups (proposed) |
| `DOCTHREAD_OIDC_ROLE_CLAIM` | `docthread_role` | Claim holding the DocThread role (proposed) |
| `DOCTHREAD_OIDC_TENANT_CLAIM` | `tid` | Claim holding the tenant id (proposed) |
| `DOCTHREAD_OIDC_DEFAULT_ROLE` | `member` | Role when the claim names none (proposed) |
| `DOCTHREAD_OIDC_DEFAULT_TENANT` | `default` | Tenant when the claim is missing (proposed) |
| `DOCTHREAD_OIDC_AUTO_CREATE_TENANT` | `false` | Create unknown tenants on first login (proposed) |

"Proposed" settings are read with `getattr(settings, name, default)` and work as soon as they are added to
`src/docthread/config.py`.

### Identity provider examples

Keycloak (self-hosted, open source):

```bash
DOCTHREAD_OIDC_ISSUER=https://sso.example.com/realms/brightvale
DOCTHREAD_OIDC_JWKS_URL=https://sso.example.com/realms/brightvale/protocol/openid-connect/certs
DOCTHREAD_OIDC_AUDIENCE=docthread-api            # add an "audience" mapper to the client
DOCTHREAD_OIDC_ROLE_CLAIM=realm_access.roles  # create realm roles docthread-admin, docthread-member, ...
DOCTHREAD_OIDC_GROUPS_CLAIM=groups            # "group membership" mapper, full path off
DOCTHREAD_OIDC_TENANT_CLAIM=tid               # "hardcoded claim" mapper with the tenant id
```

Microsoft Entra ID (Azure AD):

```bash
DOCTHREAD_OIDC_ISSUER=https://login.microsoftonline.com/<directory-id>/v2.0
DOCTHREAD_OIDC_JWKS_URL=https://login.microsoftonline.com/<directory-id>/discovery/v2.0/keys
DOCTHREAD_OIDC_AUDIENCE=api://docthread           # the Application ID URI of your API app registration
DOCTHREAD_OIDC_ROLE_CLAIM=roles               # app roles: admin, member, viewer
DOCTHREAD_OIDC_GROUPS_CLAIM=groups            # group object ids; name DocThread groups after them
DOCTHREAD_OIDC_TENANT_CLAIM=tid               # the Entra directory id becomes the DocThread tenant id
```

Okta:

```bash
DOCTHREAD_OIDC_ISSUER=https://brightvale.okta.com/oauth2/default
DOCTHREAD_OIDC_JWKS_URL=https://brightvale.okta.com/oauth2/default/v1/keys
DOCTHREAD_OIDC_AUDIENCE=api://docthread
DOCTHREAD_OIDC_ROLE_CLAIM=docthread_role          # custom claim on the authorization server
DOCTHREAD_OIDC_GROUPS_CLAIM=groups            # "groups" claim with a filter such as Matches regex docthread-.*
DOCTHREAD_OIDC_DEFAULT_TENANT=brightvale
```

Google (Google Workspace sign-in; ID tokens carry no roles or groups, so use defaults):

```bash
DOCTHREAD_OIDC_ISSUER=https://accounts.google.com
DOCTHREAD_OIDC_JWKS_URL=https://www.googleapis.com/oauth2/v3/certs
DOCTHREAD_OIDC_AUDIENCE=<your-oauth-client-id>.apps.googleusercontent.com
DOCTHREAD_OIDC_DEFAULT_ROLE=viewer
DOCTHREAD_OIDC_DEFAULT_TENANT=brightvale
```

## Try it

```bash
cd /home/user/docthread
PYTHONPATH=src python3 - <<'EOF'
from docthread.config import Settings
from docthread.container import DocThread
c = DocThread(Settings(env="test", mode="mock", database_url="sqlite:///:memory:"))
tenant, key = c.auth.create_tenant("Brightvale", "owner@brightvale.example")
owner = c.auth.authenticate(f"Bearer {key}")
print(tenant["id"], key[:12] + "...", owner.role)
rec, _ = c.auth.create_api_key(owner, "ci bot", role="service", expires_in_days=30)
print(rec["prefix"], rec["role"], rec["expires_at"][:10])
print(c.auth.verify_jwt(c.auth.issue_jwt(owner)).auth_method)
EOF
```

Expected (ids, prefixes and dates differ each run):

```text
t_78ad8eabfde348b88841 sk_live_QnYS... owner
sk_live_sO0W service 2027-01-27
jwt
```

Against the running API: `curl -H "Authorization: Bearer $DOCTHREAD_BOOTSTRAP_ADMIN_KEY" localhost:8000/v1/auth/me`
returns your role and the `permissions` list.

## Tests

`python3 -m pytest tests/unit/auth -q` covers: the full RBAC matrix, ABAC chunk rules, key format and hashing
(no plaintext in any row), scope escalation refused, expired / revoked keys, disabled users losing keys and
JWTs, last-owner protection, tenant isolation, audit rows, JWT round trip, expiry, tampering, wrong audience and
`alg=none`, the prod secret check, bootstrap and key rotation, and OIDC with a locally generated RSA key and a
mocked JWKS client (wrong issuer, wrong audience, foreign signature, expired, unknown tenant).

## Production notes

- **Secrets**: put `DOCTHREAD_JWT_SECRET` and `DOCTHREAD_BOOTSTRAP_ADMIN_KEY` in a Kubernetes Secret or Vault, never in
  Git. After setup, remove the bootstrap key (or rotate it) and use per-person keys or OIDC.
- **JWTs cannot be revoked one by one**; keep `DOCTHREAD_JWT_TTL_S` short (15 minutes). Disabling a user stops their
  JWTs at the next request because `verify_jwt` checks the user row.
- **Key leaks**: answers are scanned for `sk_live_` keys (doc 14), and `last_used_at` plus the audit log show
  when a key was used. Revoke and reissue.
- **OIDC**: if the IdP is down, cached JWKS keys keep working for an hour; new key ids fail. Never set
  `DOCTHREAD_OIDC_AUTO_CREATE_TENANT=true` on a multi-company IdP you do not control.
- **Postgres**: the same SQL runs on Postgres (`DOCTHREAD_DATABASE_URL=postgresql://...`); add row-level security
  on `tenant_id` as a second wall if your compliance team asks for defence in depth.
- Every 401 increments `docthread_auth_failures_total{reason}`; alert on spikes (credential stuffing).

## Build on it

- [ ] Add a `revoked_tokens` table keyed by `jti` and check it in `verify_jwt`, so admins can kill one session.
- [ ] Add per-key IP allow-lists (a `cidrs` column) and check them in `authenticate_api_key`.
- [ ] Add a SCIM endpoint so the IdP can disable users in DocThread the moment they leave the company.
- [ ] Write a test that a `viewer` key cannot reach a chunk in group `field-crew` through `POST /v1/search`.

## Course mapping

Covers branch 11 (multi-tenant: tenants, RBAC, document-level access) of the DocuMind RAG course by
krishnaik06/AIsystemdesign, extended with API key scoping, OIDC single sign-on and an audit log.
