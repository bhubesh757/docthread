"""Cross-cutting behaviour: probes, request ids, headers, errors, auth, rate limits, OpenAPI, web app."""

from __future__ import annotations

from fastapi.testclient import TestClient

from docthread.api.app import create_app


def test_healthz_and_readyz(client):
    assert client.get("/healthz").json() == {"status": "ok", "checks": {}}
    r = client.get("/readyz")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["checks"]["database"]["ok"] is True
    assert body["checks"]["vector_store"]["ok"] is True


def test_readyz_503_when_database_down(client, container, monkeypatch):
    monkeypatch.setattr(container.db, "ping", lambda: False)
    r = client.get("/readyz")
    assert r.status_code == 503
    assert r.json()["status"] == "degraded"


def test_metrics_use_route_templates_not_raw_paths(client, h):
    client.get("/v1/sessions/ses_does_not_exist_12345", headers=h.member)
    text = client.get("/metrics").text
    assert "docthread_http_requests_total" in text
    assert 'route="/v1/sessions/{session_id}"' in text
    assert "ses_does_not_exist_12345" not in text


def test_request_id_echoed_and_generated(client):
    r = client.get("/healthz", headers={"X-Request-ID": "abc-123"})
    assert r.headers["x-request-id"] == "abc-123"
    r2 = client.get("/healthz")
    assert r2.headers["x-request-id"].startswith("req_")
    r3 = client.get("/healthz", headers={"X-Request-ID": "bad id with spaces <script>"})
    assert r3.headers["x-request-id"].startswith("req_")


def test_security_headers(client):
    r = client.get("/v1/info")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert "max-age" in r.headers["strict-transport-security"]
    docs = client.get("/docs")
    assert "cdn.jsdelivr.net" in docs.headers["content-security-policy"]


def test_info_is_public_and_has_no_secrets(client):
    r = client.get("/v1/info")
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "mock" and body["vector_store"] == "memory"
    assert "jwt" not in r.text.lower() and "change-me" not in r.text


def test_missing_credentials_401_error_body(client):
    r = client.get("/v1/auth/me")
    assert r.status_code == 401
    err = r.json()["error"]
    assert err["code"] == "unauthorized"
    assert err["request_id"] == r.headers["x-request-id"]
    assert r.headers["www-authenticate"].startswith("Bearer")


def test_me_with_api_key_and_bearer_jwt(client, h):
    me = client.get("/v1/auth/me", headers=h.member).json()
    assert me["tenant_id"] == "t1" and me["role"] == "member"
    assert "chat:ask" in me["permissions"] and "users:manage" not in me["permissions"]
    tok = client.post("/v1/auth/token", json={"api_key": h.member["X-API-Key"]}).json()
    assert tok["token_type"] == "bearer" and tok["expires_in"] == 900
    me2 = client.get("/v1/auth/me", headers={"Authorization": f"Bearer {tok['access_token']}"}).json()
    assert me2["user_id"] == me["user_id"]


def test_forbidden_for_missing_permission(client, h):
    r = client.post("/v1/users", json={"email": "x@brightvale.example"}, headers=h.viewer)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "forbidden"


def test_rate_limit_429_with_retry_after(client, container, h):
    container.rate_limiter.limit = 2
    assert client.get("/v1/documents", headers=h.member).status_code == 200
    assert client.get("/v1/documents", headers=h.member).status_code == 200
    r = client.get("/v1/documents", headers=h.member)
    assert r.status_code == 429
    assert r.headers["retry-after"] == "17"
    assert r.json()["error"]["code"] == "rate_limited"


def test_validation_error_body(client, h):
    r = client.post("/v1/chat", json={"question": ""}, headers=h.member)
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "validation_failed"
    assert err["details"]["errors"][0]["loc"][-1] == "question"


def test_unhandled_error_hides_stack_trace(client, container, h, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("database password=hunter2 exploded")

    monkeypatch.setattr(container.pipeline, "ask", boom)
    r = client.post("/v1/chat", json={"question": "hi"}, headers=h.member)
    assert r.status_code == 500
    assert r.json()["error"]["code"] == "internal_error"
    assert "hunter2" not in r.text and "Traceback" not in r.text


def test_unknown_route_is_json_404(client):
    r = client.get("/v1/nope")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_body_too_large_413(make_container, h):
    with TestClient(create_app(make_container(max_upload_mb=1))) as tc:
        big = b"x" * (1024 * 1024 + 100 * 1024)
        r = tc.post(
            "/v1/documents?sync=true", files={"file": ("big.md", big, "text/markdown")}, headers=h.member
        )
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "payload_too_large"


def test_cors_preflight(client):
    r = client.options(
        "/v1/chat",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "http://localhost:5173"
    bad = client.options(
        "/v1/chat", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"}
    )
    assert "access-control-allow-origin" not in bad.headers


def test_openapi_documents_every_route(client):
    spec = client.get("/openapi.json").json()
    paths = spec["paths"]
    for p in (
        "/v1/chat",
        "/v1/search",
        "/v1/documents",
        "/v1/sessions/{session_id}",
        "/v1/admin/stats",
        "/v1/auth/token",
        "/v1/tenants",
        "/v1/api-keys",
        "/v1/feedback",
        "/v1/eval/run",
        "/healthz",
    ):
        assert p in paths, p
    for path, ops in paths.items():
        for op in ops.values():
            assert op.get("summary"), f"{path} has no summary"


def test_auth_disabled_uses_dev_principal(make_container):
    with TestClient(create_app(make_container(auth_enabled=False))) as tc:
        me = tc.get("/v1/auth/me").json()
    assert me["user_id"] == "u_dev" and me["auth_method"] == "anonymous"


def test_lifespan_runs_bootstrap(client, container):
    assert container.auth.bootstrapped is True


def test_web_app_spa_fallback(make_container, tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>docthread app</html>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("nope")
    c = make_container()
    c.settings.__dict__["web_dist"] = str(dist)
    with TestClient(create_app(c)) as tc:
        root = tc.get("/", follow_redirects=False)
        assert root.status_code == 307 and root.headers["location"] == "/app/"
        assert "docthread app" in tc.get("/app/").text
        assert "docthread app" in tc.get("/app/settings/keys").text
        js = tc.get("/app/assets/app.js")
        assert js.text == "console.log(1)" and "immutable" in js.headers["cache-control"]
        assert "nope" not in tc.get("/app/../secret.txt").text
        assert "script-src 'self'" in tc.get("/app/").headers["content-security-policy"]
