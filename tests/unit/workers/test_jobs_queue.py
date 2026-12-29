from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from docthread.container import set_container
from docthread.core.errors import Forbidden, NotFound, PIIRejected, UnsupportedFile, ValidationFailed
from docthread.core.models import Principal
from docthread.workers import tasks
from docthread.workers.queue import JobQueue, is_retryable

DOC = b"# Billing\n\nThe late fee is capped at 25 dollars per bill.\n"


def test_inline_ingest_job(c: Any, member: Principal, tmp_path: Path) -> None:
    job = c.jobs.submit(
        "ingest", {"filename": "billing.md", "data": DOC, "metadata": {"owner": "ops"}}, member
    )
    assert job["status"] == "succeeded" and job["attempts"] == 1 and job["kind"] == "ingest"
    assert job["result"]["source"] == "billing.md" and job["result"]["chunks"] >= 1
    assert job["payload"] == {"filename": "billing.md", "groups": ["public"]}
    row = c.db.one("SELECT payload FROM jobs WHERE id = ?", (job["id"],))
    stored = json.loads(row["payload"])
    assert "data" not in stored and len(stored["sha256"]) == 64  # bytes live in the originals store
    assert (tmp_path / "originals" / "t1" / stored["sha256"]).read_bytes() == DOC
    assert {ch.metadata["owner"] for ch in c.store.iter_chunks("t1")} == {"ops"}


def test_submit_validation(c: Any, member: Principal) -> None:
    viewer = member.model_copy(update={"role": "viewer"})
    with pytest.raises(Forbidden):
        c.jobs.submit("ingest", {"filename": "a.md", "data": DOC}, viewer)
    with pytest.raises(ValidationFailed):
        c.jobs.submit("explode", {}, member)
    with pytest.raises(ValidationFailed):
        c.jobs.submit("ingest", {"filename": "a.md"}, member)
    with pytest.raises(UnsupportedFile):
        c.jobs.submit("ingest", {"filename": "a.exe", "data": b"x"}, member)
    with pytest.raises(Forbidden):  # group check happens at submit time, not later in the worker
        c.jobs.submit("ingest", {"filename": "a.md", "data": DOC, "groups": ["finance"]}, member)
    with pytest.raises(ValidationFailed):
        c.jobs.submit("delete", {}, member)
    assert c.db.one("SELECT COUNT(*) AS n FROM jobs")["n"] == 0


def test_retries_with_exponential_backoff(
    c: Any, member: Principal, no_sleep: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = tasks.execute
    failures = {"left": 2}

    def flaky(c_: Any, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        if failures["left"]:
            failures["left"] -= 1
            raise ConnectionError("vector store unreachable")
        return real(c_, kind, payload)

    monkeypatch.setattr(tasks, "execute", flaky)
    job = c.jobs.submit("ingest", {"filename": "a.md", "data": DOC}, member)
    assert job["status"] == "succeeded" and job["attempts"] == 3
    assert no_sleep == [1.0, 2.0]


def test_gives_up_after_max_retries(
    make_container: Any, member: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = make_container(job_max_retries=2)
    slept: list[float] = []
    c.jobs.sleep = slept.append

    def always(c_: Any, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        raise TimeoutError("embedding API timed out")

    monkeypatch.setattr(tasks, "execute", always)
    job = c.jobs.submit("ingest", {"filename": "a.md", "data": DOC}, member)
    assert job["status"] == "failed" and job["attempts"] == 3 and "TimeoutError" in job["error"]
    assert slept == [1.0, 2.0]


def test_client_errors_are_not_retried(make_container: Any, member: Principal) -> None:
    c = make_container(pii_policy="reject")
    c.jobs.sleep = lambda s: pytest.fail("should not back off")
    job = c.jobs.submit("ingest", {"filename": "a.md", "data": b"mail a@b.io"}, member)
    assert job["status"] == "failed" and job["attempts"] == 1 and job["error"].startswith("pii_rejected")
    assert not is_retryable(PIIRejected("x")) and is_retryable(RuntimeError("x"))


def test_reindex_and_delete_jobs(c: Any, member: Principal) -> None:
    c.jobs.submit("ingest", {"filename": "a.md", "data": DOC}, member)
    re_job = c.jobs.submit("reindex", {"sources": ["a.md"]}, member)
    assert re_job["status"] == "succeeded" and re_job["result"]["count"] == 1
    del_job = c.jobs.submit("delete", {"source": "a.md"}, member)
    assert del_job["status"] == "succeeded" and del_job["result"]["deleted"] >= 1
    assert list(c.store.iter_chunks("t1")) == []


def test_visibility(
    c: Any, member: Principal, member2: Principal, admin: Principal, outsider: Principal
) -> None:
    job = c.jobs.submit("ingest", {"filename": "a.md", "data": DOC}, member)
    assert c.jobs.get(job["id"], admin)["id"] == job["id"]
    with pytest.raises(NotFound):
        c.jobs.get(job["id"], member2)
    with pytest.raises(NotFound):
        c.jobs.get(job["id"], outsider)
    assert c.jobs.list(outsider) == [] and c.jobs.list(member2) == []
    assert [j["id"] for j in c.jobs.list(member)] == [job["id"]]


def test_thread_backend(make_container: Any, member: Principal) -> None:
    c = make_container(queue_backend="thread")
    try:
        job = c.jobs.submit("ingest", {"filename": "a.md", "data": DOC}, member)
        assert job["status"] in ("queued", "running", "succeeded")
        assert c.jobs.wait(job["id"], member, timeout=10)["status"] == "succeeded"
    finally:
        c.jobs.shutdown()


def test_db_backend_and_polling(c: Any, member: Principal) -> None:
    q = JobQueue(c, backend="db")
    job = q.submit("ingest", {"filename": "a.md", "data": DOC}, member)
    assert job["status"] == "queued"
    from docthread.observability.metrics import QUEUE_DEPTH

    assert QUEUE_DEPTH._value.get() >= 1
    assert q.run_pending() == 1
    assert q.get(job["id"], member)["status"] == "succeeded"
    assert q.run(job["id"]) is False  # already done: cannot be claimed twice
    assert q.run_pending() == 0


def test_rq_backend_with_fakeredis(c: Any, member: Principal, monkeypatch: pytest.MonkeyPatch) -> None:
    fakeredis = pytest.importorskip("fakeredis")
    rq = pytest.importorskip("rq")
    queue = rq.Queue("docthread-test", connection=fakeredis.FakeStrictRedis(), is_async=False)
    q = JobQueue(c, backend="rq")
    monkeypatch.setattr(q, "_rq_queue", lambda: queue)
    c.jobs = q
    set_container(c)
    try:
        job = q.submit("ingest", {"filename": "a.md", "data": DOC}, member)
    finally:
        set_container(None)
    assert job["status"] == "succeeded"


def test_rq_backend_needs_redis_url(c: Any, member: Principal) -> None:
    q = JobQueue(c, backend="rq")
    with pytest.raises(ValidationFailed):
        q._rq_queue()


def test_metrics_counted(c: Any, member: Principal) -> None:
    from docthread.observability.metrics import INGEST_JOBS

    before = INGEST_JOBS.labels("succeeded")._value.get()
    c.jobs.submit("ingest", {"filename": "a.md", "data": DOC}, member)
    assert INGEST_JOBS.labels("succeeded")._value.get() == before + 1


def test_principal_from_payload() -> None:
    p = tasks.principal_from_payload(
        {"principal": {"user_id": "u", "tenant_id": "t", "role": "admin", "groups": ["g"]}}
    )
    assert p.tenant_id == "t" and p.role == "admin" and p.auth_method == "internal"
    with pytest.raises(ValidationFailed):
        tasks.principal_from_payload({})
