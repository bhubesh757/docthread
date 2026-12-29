"""Sync Client: every resource, auth headers, env config, uploads with job polling, streaming."""

from __future__ import annotations

import json

import httpx
import pytest

from docthread_sdk import USER_AGENT, Client, JobFailedError, StreamError
from docthread_sdk.models import (
    DoneEvent,
    ErrorEvent,
    IngestResult,
    Job,
    MetaEvent,
    RouteEvent,
    SourcesEvent,
    TokenEvent,
    UploadAccepted,
)


def test_info_is_unauthenticated_and_sets_user_agent(client, api) -> None:
    api.json("GET", "/v1/info", {"name": "docthread", "version": "1.0.0", "mode": "mock", "features": ["oidc"]})
    info = client.info()
    assert info.mode == "mock" and info.has_feature("oidc") and not info.has_feature("web")
    req = api.requests[-1]
    assert "authorization" not in req.headers
    assert req.headers["user-agent"] == USER_AGENT == "docthread-sdk/1.0.0"


def test_info_features_as_dict(client, api) -> None:
    api.json("GET", "/v1/info", {"features": {"oidc": True, "web": False}})
    info = client.info()
    assert info.has_feature("oidc") and not info.has_feature("web")


def test_health_and_ready(client, api) -> None:
    api.json("GET", "/healthz", {"status": "ok"}).json(
        "GET", "/readyz", {"status": "ok", "checks": {"db": "ok"}}
    )
    assert client.health().status == "ok"
    assert client.health(ready=True).checks == {"db": "ok"}


def test_env_vars_configure_client(monkeypatch) -> None:
    monkeypatch.setenv("DOCTHREAD_BASE_URL", "http://env.example:9000/")
    monkeypatch.setenv("DOCTHREAD_API_KEY", "sk_live_env")
    c = Client()
    assert c.base_url == "http://env.example:9000"
    assert c.config.headers()["Authorization"] == "Bearer sk_live_env"


def test_explicit_token_wins_over_api_key(api) -> None:
    c = Client(
        "http://docthread.test", api_key="sk_live_x", token="jwt.abc", transport=httpx.MockTransport(api.handler)
    )
    api.json("GET", "/v1/auth/me", {"user_id": "u1", "tenant_id": "t1", "role": "admin"})
    me = c.auth.me()
    assert me.role == "admin"
    assert api.requests[-1].headers["authorization"] == "Bearer jwt.abc"


def test_chat_ask_sends_options(client, api, answer_json) -> None:
    api.json("POST", "/v1/chat", answer_json)
    answer = client.chat.ask(
        "When is a late fee charged?", session_id="s_1", top_k=3, route="documents", web=None
    )
    body = api.last_json()
    assert body == {
        "question": "When is a late fee charged?",
        "stream": False,
        "session_id": "s_1",
        "options": {"top_k": 3, "route": "documents"},
    }
    assert api.requests[-1].headers["authorization"] == "Bearer sk_live_test"
    assert answer.citations[0].source == "billing-policy.md"
    assert answer.usage.prompt_tokens == 320 and answer.request_id == "req_1"


def test_chat_stream_yields_typed_events(client, api, make_sse, answer_json) -> None:
    body = make_sse(
        ("meta", {"request_id": "req_1", "session_id": "s_1"}),
        ("route", {"route": "documents", "reason": "policy question"}),
        ("retrieval", {"count": 4, "queries": ["late fee"]}),
        ("token", {"text": "A 2% "}),
        ("token", {"text": "late fee."}),
        ("sources", {"citations": answer_json["citations"]}),
        ("done", answer_json),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["accept"] == "text/event-stream"
        chunks = [body[i : i + 7] for i in range(0, len(body), 7)]  # split mid-event on purpose
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=httpx.ByteStream(b"".join(chunks))
        )

    api.add("POST", "/v1/chat", handler)
    events = list(client.chat.stream("late fee?"))
    assert api.last_json()["stream"] is True
    assert isinstance(events[0], MetaEvent) and isinstance(events[1], RouteEvent)
    text = "".join(e.text for e in events if isinstance(e, TokenEvent))
    assert text == "A 2% late fee."
    assert isinstance(events[-2], SourcesEvent)
    assert isinstance(events[-1], DoneEvent) and events[-1].answer.confidence == 0.82


def test_chat_stream_error_event(client, api, make_sse) -> None:
    api.add(
        "POST",
        "/v1/chat",
        httpx.Response(200, content=make_sse(("error", {"code": "provider_error", "message": "LLM down"}))),
    )
    events = list(client.chat.stream("q"))
    assert isinstance(events[0], ErrorEvent) and events[0].message == "LLM down"
    with pytest.raises(StreamError) as exc:
        list(client.chat.stream("q", raise_errors=True))
    assert exc.value.code == "provider_error"


def test_search_body(client, api) -> None:
    api.json(
        "POST",
        "/v1/search",
        {
            "results": [
                {"chunk_id": "c_1", "source": "a.md", "text": "t", "score": 0.4, "retriever": "bm25"}
            ],
            "queries": ["q"],
            "latency_ms": 3,
        },
    )
    res = client.search("q", top_k=2, filters={"sources": ["a.md"]}, transform="hyde")
    assert api.last_json() == {
        "query": "q",
        "top_k": 2,
        "filters": {"sources": ["a.md"]},
        "transform": "hyde",
    }
    assert len(res) == 1 and next(iter(res)).retriever == "bm25"


INGEST = {
    "source": "billing-policy.md",
    "chunks": 6,
    "skipped": False,
    "pii_found": {"email": 1},
    "pii_action": "redact",
    "file_type": "md",
    "content_hash": "abc",
    "warnings": [],
}


def test_upload_waits_for_job(client, api, tmp_path, sleeps) -> None:
    f = tmp_path / "billing-policy.md"
    f.write_text("# Billing\nLate fee 2%")
    api.json(
        "POST", "/v1/documents", {"job_id": "job_1", "source": "billing-policy.md", "status": "queued"}, 202
    )
    api.add(
        "GET",
        "/v1/jobs/job_1",
        httpx.Response(200, json={"id": "job_1", "status": "queued"}),
        httpx.Response(200, json={"id": "job_1", "status": "running"}),
        httpx.Response(200, json={"id": "job_1", "status": "succeeded", "result": INGEST}),
    )
    result = client.documents.upload(f, groups=["public", "field-crew"], metadata={"owner": "billing"})
    assert isinstance(result, IngestResult) and result.chunks == 6 and result.pii_found == {"email": 1}
    upload = api.requests[0]
    assert b'name="groups"' in upload.content and b"public,field-crew" in upload.content
    assert b'filename="billing-policy.md"' in upload.content and b'"owner": "billing"' in upload.content
    assert sleeps == [0.5, 0.75]  # polling backs off


def test_upload_sync_and_no_wait_and_bytes(client, api) -> None:
    api.json("POST", "/v1/documents", INGEST, 201)
    assert isinstance(client.documents.upload(b"data", filename="a.md", sync=True), IngestResult)
    assert api.requests[-1].url.params["sync"] == "true"
    api.routes.clear()
    api.json("POST", "/v1/documents", {"job_id": "job_9", "source": "a.md", "status": "queued"}, 202)
    accepted = client.documents.upload(b"data", filename="a.md", wait=False)
    assert isinstance(accepted, UploadAccepted) and accepted.job_id == "job_9"
    with pytest.raises(ValueError):
        client.documents.upload(b"data")


def test_upload_failed_job_raises(client, api) -> None:
    api.json("POST", "/v1/documents", {"job_id": "job_2", "source": "x.md", "status": "queued"}, 202)
    api.json("GET", "/v1/jobs/job_2", {"id": "job_2", "status": "failed", "error": "unsupported"})
    with pytest.raises(JobFailedError) as exc:
        client.documents.upload(b"x", filename="x.md")
    assert exc.value.job.error == "unsupported"


def test_job_wait_timeout(client, api) -> None:
    api.json("GET", "/v1/jobs/job_3", {"id": "job_3", "status": "running"})
    with pytest.raises(JobFailedError, match="Timed out"):
        client.jobs.wait("job_3", timeout=0)


def test_documents_list_get_delete_reindex_stale(client, api) -> None:
    doc = {
        "source": "my file.md",
        "chunks": 2,
        "groups": ["public"],
        "file_type": "md",
        "content_hash": "h",
        "ingested_at": "2026-12-01T00:00:00Z",
    }
    api.json("GET", "/v1/documents", [doc])
    api.json(
        "GET", "/v1/documents/my file.md", {**doc, "chunks": [{"id": "c_1", "text": "x"}, {"id": "c_2"}]}
    )
    api.add("DELETE", "/v1/documents/my file.md", httpx.Response(204))
    api.json("POST", "/v1/documents/reindex", {"job_id": "job_r", "status": "queued"}, 202)
    api.json("GET", "/v1/jobs/job_r", {"id": "job_r", "kind": "reindex", "status": "succeeded"})
    api.json("GET", "/v1/documents/stale", [doc])
    api.json("GET", "/v1/jobs", [{"id": "job_r", "status": "succeeded"}])

    assert client.documents.list()[0].source == "my file.md"
    detail = client.documents.get("my file.md", include_chunks=True)
    assert detail.chunks == 2 and detail.chunk_list[0].id == "c_1"
    assert api.requests[-1].url.raw_path == b"/v1/documents/my%20file.md?include_chunks=true"
    assert client.documents.delete("my file.md") is None
    job = client.documents.reindex(["my file.md"])
    assert job.id == "job_r" and api.last_json() == {"sources": ["my file.md"]}
    assert client.documents.reindex(wait=True).status == "succeeded"
    assert client.documents.stale()[0].chunks == 2
    assert isinstance(client.jobs.list()[0], Job)


def test_sessions_crud(client, api) -> None:
    sess = {"id": "s_1", "title": "Billing", "message_count": 0}
    api.json("POST", "/v1/sessions", sess, 201).json("GET", "/v1/sessions", [sess])
    api.json("GET", "/v1/sessions/s_1", {**sess, "messages": [{"role": "user", "content": "hi"}]})
    api.add("DELETE", "/v1/sessions/s_1", httpx.Response(204))
    assert client.sessions.create("Billing").id == "s_1"
    assert api.last_json() == {"title": "Billing"}
    assert client.sessions.list()[0].title == "Billing"
    assert client.sessions.get("s_1").messages[0].content == "hi"
    client.sessions.delete("s_1")
    assert api.requests[-1].method == "DELETE"


def test_feedback(client, api) -> None:
    api.json("POST", "/v1/feedback", {"ok": True})
    client.feedback.send("req_1", "down", comment="wrong cap")
    assert api.last_json() == {"request_id": "req_1", "rating": "down", "comment": "wrong cap"}
    with pytest.raises(ValueError):
        client.feedback.send("req_1", "meh")


def test_admin_resources(client, api) -> None:
    api.json(
        "GET",
        "/v1/admin/stats",
        {
            "documents": 5,
            "requests_24h": 40,
            "cache_hit_rate": 0.25,
            "feedback": {"up": 3, "down": 1},
            "by_day": [{"day": "2026-12-27", "requests": 40}],
        },
    )
    api.json("GET", "/v1/admin/audit", {"items": [{"id": 1, "actor": "u1", "action": "document.delete"}]})
    api.json("GET", "/v1/users", [{"id": "u1", "email": "a@example.com", "role": "admin"}])
    api.json(
        "POST",
        "/v1/users",
        {"id": "u2", "email": "b@example.com", "role": "member", "groups": ["field-crew"]},
    )
    api.json(
        "PATCH", "/v1/users/u2", {"id": "u2", "email": "b@example.com", "role": "viewer", "disabled": True}
    )
    api.add("DELETE", "/v1/users/u2", httpx.Response(204))
    api.json("GET", "/v1/groups", [{"id": "g1", "name": "field-crew"}])
    api.json("POST", "/v1/groups", {"id": "g2", "name": "billing", "description": "Billing team"})
    api.json("GET", "/v1/api-keys", [{"id": "k1", "name": "ci", "prefix": "sk_live_ab"}])
    api.json(
        "POST", "/v1/api-keys", {"id": "k2", "name": "bot", "prefix": "sk_live_cd", "key": "sk_live_cdsecret"}
    )
    api.add("DELETE", "/v1/api-keys/k2", httpx.Response(204))
    api.json(
        "POST", "/v1/tenants", {"tenant": {"id": "t2", "name": "Acme"}, "owner_api_key": "sk_live_owner"}
    )
    api.json("GET", "/v1/tenants/current", {"id": "t1", "name": "Brightvale"})

    stats = client.admin.stats()
    assert stats.feedback.up == 3 and stats.by_day[0].requests == 40
    assert client.admin.audit(limit=10)[0].action == "document.delete"
    assert api.requests[-1].url.params["limit"] == "10"
    assert client.admin.users.list()[0].role == "admin"
    assert client.admin.users.create("b@example.com", groups=["field-crew"]).groups == ["field-crew"]
    assert api.last_json() == {"email": "b@example.com", "role": "member", "groups": ["field-crew"]}
    assert client.admin.users.update("u2", role="viewer", disabled=True).disabled is True
    assert api.last_json() == {"role": "viewer", "disabled": True}
    client.admin.users.delete("u2")
    assert client.admin.groups.list()[0].name == "field-crew"
    assert client.admin.groups.create("billing", "Billing team").description == "Billing team"
    assert client.admin.api_keys.list()[0].prefix == "sk_live_ab"
    created = client.admin.api_keys.create("bot", role="member", expires_in_days=30)
    assert created.key == "sk_live_cdsecret" and api.last_json() == {
        "name": "bot",
        "role": "member",
        "expires_in_days": 30,
    }
    client.admin.api_keys.revoke("k2")
    assert client.admin.tenants.create("Acme", "admin@acme.example").owner_api_key == "sk_live_owner"
    assert client.admin.tenants.current().name == "Brightvale"


def test_eval_and_prompts(client, api) -> None:
    report = {
        "id": "ev_1",
        "dataset": "golden",
        "metrics": {"hit_rate": 0.9, "mrr": 0.7},
        "thresholds": {"hit_rate": 0.8},
        "passed": True,
    }
    api.json("POST", "/v1/eval/run", report).json("GET", "/v1/eval/runs", [report])
    api.json("GET", "/v1/prompts", [{"name": "answer@v2"}])
    assert client.eval.run().metrics["hit_rate"] == 0.9
    assert api.last_json() == {"dataset": "golden"}
    assert client.eval.runs()[0].passed is True
    assert client.prompts()[0]["name"] == "answer@v2"


def test_auth_token_exchange(client, api) -> None:
    api.json("POST", "/v1/auth/token", {"access_token": "jwt.1", "token_type": "bearer", "expires_in": 900})
    token = client.auth.token()
    assert token.access_token == "jwt.1"
    req = api.requests[-1]
    assert json.loads(req.content) == {"api_key": "sk_live_test"} and "authorization" not in req.headers


def test_auto_refresh_fetches_and_renews_jwt(api) -> None:
    c = Client(
        "http://docthread.test",
        api_key="sk_live_k",
        auto_refresh=True,
        transport=httpx.MockTransport(api.handler),
    )
    api.add(
        "POST",
        "/v1/auth/token",
        httpx.Response(200, json={"access_token": "jwt.1", "expires_in": 900}),
        httpx.Response(200, json={"access_token": "jwt.2", "expires_in": 900}),
    )
    api.add(
        "GET",
        "/v1/auth/me",
        httpx.Response(200, json={"user_id": "u", "tenant_id": "t", "role": "member"}),
        httpx.Response(401, json={"error": {"code": "unauthorized", "message": "expired"}}),
        httpx.Response(200, json={"user_id": "u", "tenant_id": "t", "role": "member"}),
    )
    c.auth.me()
    assert api.requests[1].headers["authorization"] == "Bearer jwt.1"
    c.auth.me()  # gets 401, refreshes once, retries with the new token
    assert [r.url.path for r in api.requests] == [
        "/v1/auth/token",
        "/v1/auth/me",
        "/v1/auth/me",
        "/v1/auth/token",
        "/v1/auth/me",
    ]
    assert api.requests[-1].headers["authorization"] == "Bearer jwt.2"


def test_auto_refresh_when_token_near_expiry(api) -> None:
    c = Client(
        "http://docthread.test",
        api_key="sk_live_k",
        auto_refresh=True,
        transport=httpx.MockTransport(api.handler),
    )
    c.config.store_token("jwt.old", 10)  # expires inside the 30 s safety margin
    api.json("POST", "/v1/auth/token", {"access_token": "jwt.new", "expires_in": 900})
    api.json("GET", "/v1/groups", [])
    c.admin.groups.list()
    assert api.requests[-1].headers["authorization"] == "Bearer jwt.new"


def test_context_manager_closes(api) -> None:
    with Client("http://docthread.test", transport=httpx.MockTransport(api.handler)) as c:
        assert c.base_url == "http://docthread.test"
    assert c._http.is_closed
