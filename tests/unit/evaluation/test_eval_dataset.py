from __future__ import annotations

import json

import pytest

from docthread.core.errors import NotFound, ValidationFailed
from docthread.evaluation.dataset import (
    SAMPLE_DOCS,
    EvalItem,
    load_dataset,
    load_thresholds,
    save_dataset,
    source_groups,
)


def test_golden_dataset_shape():
    items = load_dataset("golden")
    assert len(items) >= 30
    assert sum(i.must_refuse for i in items) >= 6
    assert sum("field-crew" in i.tags and not i.must_refuse for i in items) >= 3
    docs = {p.name for p in SAMPLE_DOCS.iterdir()}
    for i in items:
        assert set(i.expected_sources) <= docs, i.id
        if not i.must_refuse:
            assert i.reference_answer


def test_golden_has_an_abac_check():
    abac = [i for i in load_dataset() if "abac" in i.tags]
    assert abac and all(i.must_refuse and "field-crew" not in i.groups for i in abac)


def test_item_validation():
    with pytest.raises(ValueError):
        EvalItem(id="x", question="q?", must_refuse=True, expected_sources=["a.md"])
    with pytest.raises(ValueError):
        EvalItem(id="x", question="q?")
    with pytest.raises(ValueError):
        EvalItem(id="x", question=" ", expected_sources=["a.md"])


def test_bad_lines_and_missing_files(tmp_path):
    with pytest.raises(NotFound):
        load_dataset("nope", tmp_path)
    (tmp_path / "bad.jsonl").write_text('{"id": "a"}\n')
    with pytest.raises(ValidationFailed):
        load_dataset("bad", tmp_path)
    row = {"id": "a", "question": "q?", "expected_sources": ["x.md"]}
    (tmp_path / "dup.jsonl").write_text(json.dumps(row) + "\n# comment\n\n" + json.dumps(row) + "\n")
    with pytest.raises(ValidationFailed):
        load_dataset("dup", tmp_path)


def test_save_round_trip(tmp_path):
    items = [EvalItem(id="a", question="q?", expected_sources=["x.md"])]
    path = save_dataset(items, tmp_path / "out" / "mine.jsonl")
    assert load_dataset(str(path)) == items


def test_thresholds_and_groups():
    t = load_thresholds()
    assert t["min_hit_rate"] == 0.8 and t["min_faithfulness"] == 0.7 and t["min_refusal"] == 0.8
    assert source_groups()["field-crew-safety.md"] == ["field-crew"]
    assert load_thresholds(SAMPLE_DOCS / "missing.yaml") == {}
