from __future__ import annotations

import sqlite3
import sys
from typing import Any

import pytest

from docthread.core.errors import Forbidden
from docthread.core.models import Principal
from docthread.multimodal import pdf as mpdf
from docthread.multimodal.graph import extract_entities, heuristic_entities
from docthread.multimodal.tables import (
    detect_text_tables,
    list_tables,
    pdf_tables,
    register_table,
    sql_name,
    tenant_tables_db,
)

TABLE_PAGE = [
    (72, 700, "Region"),
    (220, 700, "Outages"),
    (360, 700, "Hours"),
    (72, 684, "North"),
    (220, 684, "12"),
    (360, 684, "30"),
    (72, 668, "South"),
    (220, 668, "7"),
    (360, 668, "14"),
    (72, 640, "Crews restore power by priority."),
]


def test_detect_text_tables() -> None:
    text = "Intro sentence here.\nName   Count   Area\nA      1       North\nB      22      South\nEnd."
    assert detect_text_tables(text) == [
        [["Name", "Count", "Area"], ["A", "1", "North"], ["B", "22", "South"]]
    ]
    assert detect_text_tables("just prose\nmore prose") == []


@pytest.mark.parametrize("plumber", [True, False])
def test_pdf_tables_with_and_without_pdfplumber(
    files: Any, monkeypatch: pytest.MonkeyPatch, plumber: bool
) -> None:
    if plumber:
        pytest.importorskip("pdfplumber")
    else:
        monkeypatch.setitem(sys.modules, "pdfplumber", None)
    tables = pdf_tables(files.raw_pdf([TABLE_PAGE]))
    assert tables == [(1, [["Region", "Outages", "Hours"], ["North", "12", "30"], ["South", "7", "14"]])]


def test_pdf_ingest_adds_table_chunks(c: Any, member: Principal, files: Any) -> None:
    res = c.ingestor.ingest_bytes(files.raw_pdf([TABLE_PAGE]), "outages.pdf", member)
    chunks = list(c.store.iter_chunks("t1"))
    tables = [ch for ch in chunks if ch.metadata["content_type"] == "table"]
    assert res.chunks == len(chunks) == 2 and len(tables) == 1
    assert tables[0].text.startswith("| Region | Outages | Hours |") and tables[0].metadata["page"] == 1


def test_images_need_vision_enabled(
    c: Any, member: Principal, files: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mpdf, "_page_images", lambda data: [(1, "fig1.png", b"\x89PNG....")])
    res = c.ingestor.ingest_bytes(files.pdf(["A page with a chart."]), "chart.pdf", member)
    assert any("DOCTHREAD_VISION_ENABLED" in w for w in res.warnings)
    assert all(ch.metadata["content_type"] != "image" for ch in c.store.iter_chunks("t1"))


def test_images_described_when_vision_enabled(
    make_container: Any, member: Principal, files: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = make_container(vision_enabled=True)
    monkeypatch.setattr(mpdf, "_page_images", lambda data: [(2, "fig1.png", b"\x89PNG....")])
    c.ingestor.ingest_bytes(files.pdf(["Page one.", "Page two."]), "chart.pdf", member)
    images = [ch for ch in c.store.iter_chunks("t1") if ch.metadata["content_type"] == "image"]
    assert len(images) == 1 and images[0].metadata["page"] == 2
    assert images[0].text.startswith("[Figure on page 2]") and "chart.pdf" in images[0].text


def test_broken_image_extraction_only_warns(
    c: Any, member: Principal, files: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(data: bytes) -> list[Any]:
        raise RuntimeError("bad image")

    monkeypatch.setattr(mpdf, "_page_images", boom)
    res = c.ingestor.ingest_bytes(files.pdf(["Text page."]), "x.pdf", member)
    assert res.chunks == 1 and any("image extraction failed" in w for w in res.warnings)


def test_register_table_types_and_catalog(c: Any, member: Principal) -> None:
    out = register_table(
        c,
        member,
        "2026 Outages!",
        [
            ["Region", "Outages", "Hours", "Zip"],
            ["North", "12", "30.5", "007"],
            ["South", "1,200", "", "010"],
        ],
        source="o.csv",
        groups=["public"],
    )
    assert out["table"] == "t_2026_outages" and out["columns"] == ["region", "outages", "hours", "zip"]
    with sqlite3.connect(out["db"]) as conn:
        cols = {r[1]: r[2] for r in conn.execute("PRAGMA table_info(t_2026_outages)")}
        rows = conn.execute(
            "SELECT region, outages, hours, zip FROM t_2026_outages ORDER BY region"
        ).fetchall()
    assert cols == {"region": "TEXT", "outages": "INTEGER", "hours": "REAL", "zip": "TEXT"}
    assert rows == [("North", 12, 30.5, "007"), ("South", 1200, None, "010")]
    assert list_tables(c, member)[0]["table"] == "t_2026_outages"


def test_register_table_from_dicts_and_permissions(
    c: Any, member: Principal, viewer: Principal, other_tenant: Principal
) -> None:
    register_table(c, member, "crew", [{"name": "A", "shift": 1}, {"name": "B"}], groups=["field-crew"])
    assert list_tables(c, member) == []  # hidden: member is not in field-crew
    admin = Principal(user_id="a", tenant_id="t1", role="admin")
    assert list_tables(c, admin)[0]["columns"] == ["name", "shift"]
    assert list_tables(c, other_tenant) == []
    assert tenant_tables_db(c, "t1") != tenant_tables_db(c, "t2")
    with pytest.raises(Forbidden):
        register_table(c, viewer, "x", [["a"], ["1"]])


def test_csv_and_xlsx_ingest_register_sql_tables(c: Any, member: Principal, files: Any) -> None:
    c.ingestor.ingest_bytes(b"region,outages\nNorth,12\nSouth,7\n", "Outages 2026.csv", member)
    c.ingestor.ingest_bytes(files.xlsx({"Bills": [["id", "amount"], [1, 9.5]]}), "book.xlsx", member)
    names = {t["table"] for t in list_tables(c, member)}
    assert names == {"outages_2026", "book_bills"}
    with sqlite3.connect(tenant_tables_db(c, "t1")) as conn:
        assert conn.execute("SELECT SUM(outages) FROM outages_2026").fetchone()[0] == 19


def test_sql_name() -> None:
    assert sql_name("Sales Q1 (EU)") == "sales_q1_eu"
    assert sql_name("_docthread_tables") == "docthread_tables"
    assert sql_name("sqlite_master") == "t_sqlite_master"
    assert sql_name("!!!") == "t"


def test_extract_entities_falls_back_offline(c: Any) -> None:
    out = extract_entities(c, "Brightvale Energy escalates E-317 to the Revenue Protection team.")
    names = {e["name"] for e in out["entities"]}
    assert out["method"] == "heuristic" and {"Brightvale Energy", "E-317", "Revenue Protection"} <= names
    assert heuristic_entities("The cat.") == []
