"""End to end with the REAL components (no stubs), in mock mode: FakeLLM, HashEmbedder, memory stores.

Walks the platform the way an operator and two customers would:
bootstrap key -> tenant -> API keys -> upload sample docs -> cited answer -> SSE stream ->
tenant isolation -> group isolation (field-crew) -> feedback -> admin stats -> MCP tools.

Run: python3 -m pytest tests/integration -m integration -q
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from docthread.api.app import create_app
from docthread.config import Settings
from docthread.container import DocThread

pytestmark = pytest.mark.integration

DOCS = Path(__file__).resolve().parents[2] / "data" / "sample" / "docs"
BOOTSTRAP = "sk_live_" + "integrationbootstrapkey0123456789"
GROUPS = {"field-crew-safety.md": "field-crew"}


def key_headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def sse_events(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        out.append((fields["event"], json.loads(fields["data"])))
    return out


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory):  # type: ignore[no-untyped-def]
    tmp = tmp_path_factory.mktemp("e2e")
    settings = Settings(
        env="test",
        mode="mock",
        data_dir=str(tmp),
        database_url=f"sqlite:///{tmp}/docthread.db",
        vector_store="memory",
        queue_backend="inline",
        bootstrap_admin_key=SecretStr(BOOTSTRAP),
        rate_limit_per_minute=10_000,
        sql_route_db=str(tmp / "brightvale.db"),
    )
    c = DocThread(settings)
    with TestClient(create_app(c)) as client:
        boot = key_headers(BOOTSTRAP)
        a = client.post(
            "/v1/tenants",
            json={"name": "Brightvale Energy", "admin_email": "ops@brightvale.example"},
            headers=boot,
        )
        assert a.status_code == 201, a.text
        b = client.post(
            "/v1/tenants",
            json={"name": "Northwind Grid", "admin_email": "it@northwind.example"},
            headers=boot,
        )
        assert b.status_code == 201, b.text
        owner_a, owner_b = a.json()["owner_api_key"], b.json()["owner_api_key"]
        member = client.post(
            "/v1/api-keys",
            json={"name": "member", "role": "member", "groups": []},
            headers=key_headers(owner_a),
        )
        crew = client.post(
            "/v1/api-keys",
            json={"name": "crew", "role": "member", "groups": ["field-crew"]},
            headers=key_headers(owner_a),
        )
        assert member.status_code == 201 and crew.status_code == 201, (member.text, crew.text)
        for f in sorted(DOCS.glob("*.md")):
            r = client.post(
                "/v1/documents?sync=true",
                headers=key_headers(owner_a),
                files={"file": (f.name, f.read_bytes(), "text/markdown")},
                data={"groups": GROUPS.get(f.name, "public")},
            )
            assert r.status_code == 201, r.text
            assert r.json()["chunks"] > 0
        yield {
            "client": client,
            "c": c,
            "owner_a": owner_a,
            "owner_b": owner_b,
            "member": member.json()["key"],
            "crew": crew.json()["key"],
        }


def test_whoami(world):
    me = world["client"].get("/v1/auth/me", headers=key_headers(world["member"])).json()
    assert me["role"] == "member" and "chat:ask" in me["permissions"]


def test_jwt_exchange(world):
    client = world["client"]
    tok = client.post("/v1/auth/token", json={"api_key": world["member"]}).json()
    me = client.get("/v1/auth/me", headers=key_headers(tok["access_token"])).json()
    assert me["auth_method"] == "jwt"


def test_cited_answer(world):
    r = world["client"].post(
        "/v1/chat",
        json={"question": "How much is the late fee on a bill?"},
        headers=key_headers(world["member"]),
    )
    assert r.status_code == 200, r.text
    ans = r.json()
    assert ans["citations"], ans
    assert "billing-policy.md" in {c["source"] for c in ans["citations"]}
    assert ans["request_id"] and not ans["refused"]
    world["request_id"] = ans["request_id"]


def test_streamed_answer(world):
    r = world["client"].post(
        "/v1/chat",
        json={"question": "When are bills due?", "stream": True},
        headers=key_headers(world["member"]),
    )
    assert r.status_code == 200
    names = [e for e, _ in sse_events(r.text)]
    assert names[0] == "meta" and names[-1] == "done", names
    assert "token" in names and "sources" in names


def test_search_is_tenant_isolated(world):
    client = world["client"]
    hits_a = client.post(
        "/v1/search", json={"query": "late fee"}, headers=key_headers(world["member"])
    ).json()
    assert hits_a["results"]
    hits_b = client.post(
        "/v1/search", json={"query": "late fee"}, headers=key_headers(world["owner_b"])
    ).json()
    assert hits_b["results"] == []
    assert client.get("/v1/documents", headers=key_headers(world["owner_b"])).json() == []
    ans_b = client.post(
        "/v1/chat", json={"question": "How much is the late fee?"}, headers=key_headers(world["owner_b"])
    ).json()
    assert not ans_b["citations"]


def test_group_isolation_for_field_crew_doc(world):
    client = world["client"]
    q = {"query": "wind gusts overhead line work lone working check in", "top_k": 10}
    member_hits = client.post("/v1/search", json=q, headers=key_headers(world["member"])).json()["results"]
    assert "field-crew-safety.md" not in {h["source"] for h in member_hits}
    crew_hits = client.post("/v1/search", json=q, headers=key_headers(world["crew"])).json()["results"]
    assert "field-crew-safety.md" in {h["source"] for h in crew_hits}
    member_docs = {
        d["source"] for d in client.get("/v1/documents", headers=key_headers(world["member"])).json()
    }
    assert "field-crew-safety.md" not in member_docs and "billing-policy.md" in member_docs
    r = client.get("/v1/documents/field-crew-safety.md", headers=key_headers(world["member"]))
    assert r.status_code == 404


def test_async_upload_job(world):
    client = world["client"]
    r = client.post(
        "/v1/documents",
        headers=key_headers(world["owner_a"]),
        files={"file": ("faq.md", b"# FAQ\nMeters are read every 30 days.", "text/markdown")},
    )
    assert r.status_code == 202, r.text
    job = world["c"].jobs.wait(r.json()["job_id"], world["c"].auth.authenticate(None, world["owner_a"]), 10)
    assert job["status"] == "succeeded", job
    assert client.get(f"/v1/jobs/{job['id']}", headers=key_headers(world["owner_b"])).status_code == 404


def test_feedback_and_admin_stats(world):
    client = world["client"]
    rid = world.get("request_id", "req_missing")
    fb = client.post(
        "/v1/feedback", json={"request_id": rid, "rating": "up"}, headers=key_headers(world["member"])
    )
    assert fb.status_code == 201
    assert client.get("/v1/admin/stats", headers=key_headers(world["member"])).status_code == 403
    stats = client.get("/v1/admin/stats", headers=key_headers(world["owner_a"])).json()
    assert stats["documents"] >= 5 and stats["chunks"] > 5
    assert stats["feedback"]["up"] >= 1
    audit = client.get("/v1/admin/audit", headers=key_headers(world["owner_a"])).json()
    assert any(row["action"] == "document.upload" for row in audit)


def test_mcp_tools_share_the_same_rules(world):
    from docthread.mcp_server.server import DocThreadTools

    c = world["c"]
    tools = DocThreadTools(c)
    member = c.auth.authenticate(None, world["member"])
    found = tools.search(member, "late fee", top_k=5)
    assert "billing-policy.md" in {r["source"] for r in found["results"]}
    docs = {d["source"] for d in tools.list_documents(member)}
    assert "field-crew-safety.md" not in docs
    other = c.auth.authenticate(None, world["owner_b"])
    assert tools.search(other, "late fee")["results"] == []


async def test_mcp_sdk_round_trip(world):
    mcp = pytest.importorskip("mcp")
    from docthread.mcp_server.server import build_server

    c = world["c"]
    server = build_server(c, c.auth.authenticate(None, world["crew"]))
    async with mcp.Client(server) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert names == {"search", "ask", "list_documents", "get_source"}
        res = await client.call_tool("list_documents", {})
        assert "field-crew-safety.md" in " ".join(getattr(x, "text", "") for x in res.content)


def test_probes(world):
    client = world["client"]
    assert client.get("/readyz").status_code == 200
    assert "docthread_http_requests_total" in client.get("/metrics").text
