"""The MCP server: read-only tools, tenant isolation, auth in stdio and HTTP mode, SDK round trip."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from docthread.core.errors import NotFound, Unauthorized
from docthread.mcp_server.server import DocThreadTools, build_http_app, build_server, stdio_principal


def attr(obj, snake, camel):
    """mcp 2.x uses snake_case attributes, 1.x camelCase."""
    return getattr(obj, snake, None) if hasattr(obj, snake) else getattr(obj, camel, None)


def principal(container, key):
    return container.auth.authenticate(None, key)


def test_tools_search_respects_tenant_and_groups(container, keys):
    tools = DocThreadTools(container)
    member = principal(container, keys["member"])
    res = tools.search(member, "fee", top_k=50)
    assert {r["source"] for r in res["results"]} == {"billing-policy.md"}
    crew = tools.search(principal(container, keys["crew"]), "gusts")
    assert "field-crew-safety.md" in {r["source"] for r in crew["results"]}
    other = tools.search(principal(container, keys["other"]), "x")
    assert {r["source"] for r in other["results"]} == {"other-tenant.md"}


def test_get_source_hides_other_tenants_and_groups(container, keys):
    tools = DocThreadTools(container)
    member = principal(container, keys["member"])
    assert tools.get_source(member, "c_bill")["source"] == "billing-policy.md"
    with pytest.raises(NotFound):
        tools.get_source(member, "c_crew")  # field-crew group
    with pytest.raises(NotFound):
        tools.get_source(member, "c_t2")  # other tenant
    assert "tenant_id" not in tools.get_source(member, "c_bill")["metadata"]


def test_ask_and_list_documents(container, keys):
    tools = DocThreadTools(container)
    member = principal(container, keys["member"])
    ans = tools.ask(member, "What is the late fee?")
    assert ans["citations"][0]["chunk_id"] == "c_bill" and ans["refused"] is False
    docs = tools.list_documents(member)
    assert [d["source"] for d in docs] == ["billing-policy.md"]
    admin_docs = tools.list_documents(principal(container, keys["admin"]))
    assert {d["source"] for d in admin_docs} == {"billing-policy.md", "field-crew-safety.md"}


def test_rate_limit_applies_to_tools(container, keys):
    from docthread.core.errors import RateLimited

    container.rate_limiter.limit = 1
    tools = DocThreadTools(container)
    member = principal(container, keys["member"])
    tools.list_documents(member)
    with pytest.raises(RateLimited):
        tools.list_documents(member)


def test_principal_resolution(container, keys, monkeypatch):
    tools = DocThreadTools(container)
    with pytest.raises(Unauthorized):
        tools.principal_for(None)
    assert tools.principal_for({"authorization": f"Bearer {keys['crew']}"}).user_id == "u_crew"
    monkeypatch.delenv("DOCTHREAD_MCP_API_KEY", raising=False)
    with pytest.raises(Unauthorized):
        stdio_principal(container)
    monkeypatch.setenv("DOCTHREAD_MCP_API_KEY", keys["member"])
    assert stdio_principal(container).user_id == "u1"


async def test_sdk_round_trip_lists_tools_and_calls_search(container, keys):
    from mcp import Client

    server = build_server(container, principal(container, keys["member"]))
    async with Client(server) as client:
        tools = await client.list_tools()
        names = sorted(t.name for t in tools.tools)
        assert names == ["ask", "get_source", "list_documents", "search"]
        assert all(
            t.annotations and attr(t.annotations, "read_only_hint", "readOnlyHint") for t in tools.tools
        )
        result = await client.call_tool("search", {"query": "late fee", "top_k": 3})
        assert not attr(result, "is_error", "isError")
        payload = attr(result, "structured_content", "structuredContent") or json.loads(
            result.content[0].text
        )
        sources = {r["source"] for r in payload["results"]}
        assert sources == {"billing-policy.md"}
        denied = await client.call_tool("get_source", {"chunk_id": "c_t2"})
        assert attr(denied, "is_error", "isError") and "not_found" in denied.content[0].text
        res = await client.read_resource("docthread://documents")
        docs = json.loads(res.contents[0].text)
        assert [d["source"] for d in docs] == ["billing-policy.md"]


def test_http_gate_requires_bearer_key(container, keys):
    app, _ = build_http_app(container, path="/mcp", host="127.0.0.1")
    with TestClient(app, base_url="http://127.0.0.1:8765") as tc:
        r = tc.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"
        bad = tc.post("/mcp", json={}, headers={"Authorization": "Bearer sk_live_wrong"})
        assert bad.status_code == 401


MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "unit-test", "version": "1"},
    },
}


def test_mcp_mounted_in_api_when_enabled(container, keys):
    from docthread.api.app import create_app

    container.settings.__dict__["mcp_http_enabled"] = True
    with TestClient(create_app(container)) as tc:
        assert tc.post("/mcp", json=INIT, headers=MCP_HEADERS).status_code == 401
        r = tc.post("/mcp", json=INIT, headers={**MCP_HEADERS, "Authorization": f"Bearer {keys['member']}"})
        assert r.status_code == 200, r.text
        assert r.json()["result"]["serverInfo"]["name"] == "docthread"
