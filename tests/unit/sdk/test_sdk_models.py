"""Models stay compatible with the server's actual shapes (extra fields, summary-style eval reports)."""

from __future__ import annotations

from docthread_sdk.models import AuditEntry, DocumentDetail, EvalReport, Info, Stats


def test_document_detail_accepts_chunks_detail() -> None:
    d = DocumentDetail.model_validate(
        {"source": "a.md", "chunks": 2, "chunks_detail": [{"id": "c_1", "text": "x"}], "updated_at": "now"}
    )
    assert d.chunks == 2 and d.chunk_list[0].id == "c_1"
    assert d.model_extra == {"updated_at": "now"}


def test_eval_report_from_summary() -> None:
    r = EvalReport.model_validate(
        {
            "run_id": "20261228T1",
            "dataset": "golden",
            "summary": {"hit_rate": 1.0, "mrr": 0.75, "questions": 38, "ok": True, "label": "x"},
        }
    )
    assert r.id == "20261228T1"
    assert r.metrics == {"hit_rate": 1.0, "mrr": 0.75, "questions": 38.0}


def test_audit_entry_and_extra_fields() -> None:
    a = AuditEntry.model_validate(
        {"id": 3, "user_id": "u1", "action": "api_key.revoke", "created_at": "t", "tenant_id": "t1"}
    )
    assert a.user_id == "u1" and a.model_extra == {"tenant_id": "t1"}


def test_info_and_stats_tolerate_real_shapes() -> None:
    info = Info.model_validate(
        {"llm": "fake:gpt-4o-mini", "features": {"oidc": False, "reranker": "lexical"}}
    )
    assert not info.has_feature("oidc") and info.has_feature("reranker")
    stats = Stats.model_validate({"by_day": [{"day": "2026-12-22", "requests": 0, "cost_usd": 0.0}]})
    assert stats.by_day[0].day == "2026-12-22"
