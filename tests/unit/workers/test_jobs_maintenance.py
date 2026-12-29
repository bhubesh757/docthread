"""Polling worker, scheduler and blue-green re-index."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from docthread.core.errors import Forbidden
from docthread.core.models import Principal
from docthread.workers.bluegreen import blue_green_reindex
from docthread.workers.queue import JobQueue
from docthread.workers.scheduler import run_scheduler, scan_once
from docthread.workers.worker import poll_forever

DOC = b"# Billing\n\nThe late fee is capped at 25 dollars per bill.\n"


def test_poll_forever_runs_queued_jobs(c: Any, member: Principal) -> None:
    c.jobs = JobQueue(c, backend="db")
    for i in range(3):
        c.jobs.submit("ingest", {"filename": f"d{i}.md", "data": DOC + str(i).encode()}, member)
    assert poll_forever(c, interval_s=0, max_loops=2) == 3
    assert {j["status"] for j in c.jobs.list(member)} == {"succeeded"}


def test_worker_main_once(c: Any, member: Principal, monkeypatch: pytest.MonkeyPatch) -> None:
    from docthread.workers import worker

    c.jobs = JobQueue(c, backend="db")
    c.jobs.submit("ingest", {"filename": "a.md", "data": DOC}, member)
    monkeypatch.setattr("docthread.container.get_container", lambda: c)
    assert worker.main(["--once"]) == 0
    assert c.jobs.list(member)[0]["status"] == "succeeded"


def test_scheduler_reingests_changed_files(c: Any, admin: Principal, tmp_path: Path) -> None:
    folder = tmp_path / "kb"
    folder.mkdir()
    f = folder / "policy.md"
    f.write_text("# Policy\n\nOld rule.")
    gone = folder / "gone.md"
    gone.write_text("# Gone\n\nSoon deleted.")
    c.ingestor.ingest_path(folder, admin)
    assert scan_once(c)["reindexed"] == []
    f.write_text("# Policy\n\nNew rule about refunds.")
    gone.unlink()
    report = scan_once(c)
    assert [r["source"] for r in report["reindexed"]] == ["policy.md"]
    assert report["missing"] == [{"tenant_id": "t1", "source": "gone.md"}]
    texts = " ".join(ch.text for ch in c.store.iter_chunks("t1") if ch.source == "policy.md")
    assert "refunds" in texts and "Old rule" not in texts


def test_scheduler_reports_stale(c: Any, admin: Principal) -> None:
    now = datetime.now(UTC)
    c.ingestor.clock = lambda: now - timedelta(days=400)
    c.ingestor.ingest_bytes(DOC, "ancient.md", admin)
    c.ingestor.clock = lambda: now
    slept: list[float] = []
    reports = run_scheduler(c, 5, max_runs=2, sleep=slept.append)
    assert len(reports) == 2 and slept == [5]
    assert reports[0]["stale"]["t1"][0]["source"] == "ancient.md"


def test_scheduler_survives_errors(c: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    import docthread.workers.scheduler as sched

    monkeypatch.setattr(sched, "scan_once", lambda c_: (_ for _ in ()).throw(RuntimeError("db down")))
    assert run_scheduler(c, 0, max_runs=2, sleep=lambda s: None) == []


def test_blue_green_swaps_index(make_container: Any, admin: Principal, outsider: Principal) -> None:
    c = make_container(chunk_size=800)
    c.ingestor.ingest_bytes(DOC + b"\n\nMore text about direct debit discounts.\n" * 5, "a.md", admin)
    c.ingestor.ingest_bytes(DOC, "other.md", outsider)
    blue = c.store
    before = len(list(blue.iter_chunks("t1")))
    c.settings.chunk_size, c.settings.chunk_overlap = 20, 0
    out = blue_green_reindex(c, admin, collection="docthread_green")
    assert out["switched"] and out["collection"] == "docthread_green" and out["missing"] == []
    assert c.store is not blue
    after = list(c.store.iter_chunks("t1"))
    assert len(after) == out["chunks"] > before
    assert len(list(c.store.iter_chunks("t2"))) == 1  # other tenant carried over unchanged
    assert len(c.bm25) == len(list(c.store.iter_chunks()))
    flt = c.search_filter(admin)
    assert c.store.search(c.embedder.embed(["late fee"])[0], 1, flt)
    assert len(list(blue.iter_chunks("t1"))) == before  # old index untouched until the switch


def test_blue_green_needs_admin(c: Any, member: Principal) -> None:
    with pytest.raises(Forbidden):
        blue_green_reindex(c, member)
