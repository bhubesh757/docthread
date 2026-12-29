from __future__ import annotations

import fakeredis
import pytest
from docthread_memory_samples import build_container

from docthread.core.errors import NotFound, ValidationFailed
from docthread.core.models import Principal
from docthread.memory.conversation import ConversationMemory, clean
from docthread.memory.store import MemorySessionStore, RedisSessionStore, SQLSessionStore, build_session_store

ME = Principal(user_id="u1", tenant_id="t1")
OTHER_USER = Principal(user_id="u2", tenant_id="t1")
OTHER_TENANT = Principal(user_id="u1", tenant_id="t2")


@pytest.fixture(params=["sqlite", "memory", "redis"])
def store(request, tmp_path):
    if request.param == "sqlite":
        return SQLSessionStore(build_container(tmp_path).db)
    if request.param == "memory":
        return MemorySessionStore()
    return RedisSessionStore(fakeredis.FakeRedis())


def test_session_lifecycle(store):
    s = store.create(ME)
    assert s["message_count"] == 0 and s["title"] == ""
    store.append(s["id"], ME, "user", "How much is the late fee on my bill?", request_id="req_1")
    store.append(
        s["id"],
        ME,
        "assistant",
        "2% [c_1234567890ab]",
        sources=[{"chunk_id": "c_1234567890ab"}],
        request_id="req_1",
    )
    got = store.get(s["id"], ME, include_messages=True)
    assert got["message_count"] == 2
    assert got["title"].startswith("How much is the late fee")
    first, second = got["messages"]
    assert first["role"] == "user" and first["request_id"] == "req_1" and first["created_at"]
    assert second["sources"] == [{"chunk_id": "c_1234567890ab"}]
    assert [x["id"] for x in store.list(ME)] == [s["id"]]
    store.delete(s["id"], ME)
    with pytest.raises(NotFound):
        store.get(s["id"], ME)
    assert store.list(ME) == []


@pytest.mark.parametrize("intruder", [OTHER_USER, OTHER_TENANT])
def test_sessions_are_private(store, intruder):
    s = store.create(ME, title="mine")
    for call in (
        lambda: store.get(s["id"], intruder),
        lambda: store.messages(s["id"], intruder),
        lambda: store.append(s["id"], intruder, "user", "hi"),
        lambda: store.delete(s["id"], intruder),
        lambda: store.set_summary(s["id"], intruder, "x", 1),
    ):
        with pytest.raises(NotFound):
            call()
    assert store.list(intruder) == []
    assert store.get(s["id"], ME)["title"] == "mine"


def test_summary_round_trip(store):
    s = store.create(ME)
    assert store.get_summary(s["id"], ME) == ("", 0)
    store.set_summary(s["id"], ME, "talked about fees", 4)
    assert store.get_summary(s["id"], ME) == ("talked about fees", 4)


def test_build_session_store(tmp_path):
    assert isinstance(build_session_store(build_container(tmp_path)), SQLSessionStore)
    assert isinstance(
        build_session_store(build_container(tmp_path, session_store="memory")), MemorySessionStore
    )
    with pytest.raises(ValueError):
        build_session_store(build_container(tmp_path, session_store="redis"))


# ---------------------------------------------------------------- conversation memory
def _chat(c, n: int) -> str:
    sid = c.sessions.create(ME)["id"]
    for i in range(n):
        c.sessions.append(
            sid, ME, "user", f"Question number {i} about the late fee and billing cycle details?"
        )
        c.sessions.append(
            sid, ME, "assistant", f"Answer {i}: the late fee is 2% capped at 25 dollars. [c_00000000{i:04d}]"
        )
    return sid


def test_recent_turns_fit_budget_and_older_are_summarised(tmp_path):
    c = build_container(tmp_path, history_token_budget=120)
    sid = _chat(c, 12)
    mc = c.memory.load(sid, ME)
    assert mc.summary
    assert sum(len(t["content"]) // 4 + 5 for t in mc.turns) <= 120
    assert mc.turns[-1]["content"].startswith("Answer 11")
    assert "[c_" not in mc.text
    assert mc.text.startswith("Summary of earlier conversation:")
    calls = c.llm.models[0].calls.count("summarize")
    c.memory.load(sid, ME)  # cached summary, no new call
    assert c.llm.models[0].calls.count("summarize") == calls
    c.sessions.append(sid, ME, "user", "x " * 200)  # pushes more turns out of the window
    c.memory.load(sid, ME)
    assert c.llm.models[0].calls.count("summarize") == calls + 1


def test_short_history_has_no_summary(tmp_path):
    c = build_container(tmp_path)
    sid = _chat(c, 2)
    text, turns = c.memory.context(sid, ME)
    assert len(turns) == 4 and "Summary" not in text
    assert c.memory.context(None, ME) == ("", [])


def test_follow_up_rewrite(tmp_path):
    c = build_container(tmp_path)
    turns = [
        {"role": "user", "content": "What is the hardship plan?"},
        {"role": "assistant", "content": "It freezes debt for 6 months."},
    ]
    q, _ = c.memory.standalone("How long can a customer stay on it?", turns)
    assert "hardship" in q.lower()
    same, usage = c.memory.standalone("What is the late fee?", [])
    assert same == "What is the late fee?" and usage.prompt_tokens == 0


def test_user_facts(tmp_path):
    c = build_container(tmp_path)
    mem: ConversationMemory = c.memory
    f = mem.add_fact(ME, "I work in the  North region")
    assert f["fact"] == "I work in the North region"
    assert [x["fact"] for x in mem.list_facts(ME)] == ["I work in the North region"]
    assert mem.list_facts(OTHER_USER) == [] and mem.list_facts(OTHER_TENANT) == []
    assert "Known facts about the user: I work in the North region" in mem.load(None, ME).text
    with pytest.raises(NotFound):
        mem.delete_fact(OTHER_USER, f["id"])
    mem.delete_fact(ME, f["id"])
    assert mem.list_facts(ME) == []
    with pytest.raises(ValidationFailed):
        mem.add_fact(ME, " ")


def test_clean_strips_citation_markers():
    assert clean("Fee is 2%. [c_1a2b3c4d5e6f] Done [t_abcdef123456].") == "Fee is 2%. Done."
