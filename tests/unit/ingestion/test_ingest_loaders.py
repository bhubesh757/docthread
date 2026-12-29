from __future__ import annotations

import json

import pytest

from docthread.core.errors import UnsupportedFile
from docthread.core.models import Document
from docthread.ingestion import loaders
from docthread.ingestion.loaders import FileTooLarge, load_bytes, markdown_table, register_loader


def test_markdown_and_text_keep_content() -> None:
    md = load_bytes(b"# Title\n\nBody", "notes.md")
    assert md[0].text == "# Title\n\nBody" and md[0].metadata["file_type"] == "md"
    txt = load_bytes("caf\u00e9 menu".encode(), "menu.txt")
    assert txt[0].text == "caf\u00e9 menu" and txt[0].metadata["file_type"] == "txt"


def test_text_decoding_handles_bom_and_cp1252() -> None:
    assert load_bytes(b"\xef\xbb\xbfhello", "a.txt")[0].text == "hello"
    assert load_bytes("price \u20ac5".encode("cp1252"), "b.txt")[0].text == "price \u20ac5"


def test_html_drops_scripts_and_styles_and_keeps_headings() -> None:
    html = b"""<html><head><title>Outage page</title><style>p{color:red}</style></head>
    <body><script>alert('x')</script><h2>Severity</h2><p>SEV1 means &gt; 10,000 customers.</p>
    <noscript>enable js</noscript><ul><li>one</li><li>two</li></ul></body></html>"""
    doc = load_bytes(html, "page.htm")[0]
    assert "alert" not in doc.text and "color" not in doc.text and "enable js" not in doc.text
    assert "## Severity" in doc.text and "SEV1 means > 10,000 customers." in doc.text
    assert doc.metadata == {"file_type": "html", "title": "Outage page"}


def test_pdf_one_document_per_page(files: object) -> None:
    data = files.pdf(["Billing rules apply.\nSecond line.", "", "Outage rules on page three."])  # type: ignore[attr-defined]
    docs = load_bytes(data, "policy.pdf")
    assert [d.metadata["page"] for d in docs] == [1, 3]  # empty page skipped, numbering stays real
    assert "Billing rules apply." in docs[0].text and docs[1].metadata["file_type"] == "pdf"


def test_corrupt_pdf_is_unsupported() -> None:
    with pytest.raises(UnsupportedFile):
        load_bytes(b"%PDF-1.4 not really a pdf", "broken.pdf")


def test_docx_headings_paragraphs_and_tables(files: object) -> None:
    data = files.docx(
        [
            ("Hardship Plan", "Heading1"),
            ("Debt is frozen for 6 months.", None),  # type: ignore[attr-defined]
            ("Reviews", "Heading2"),
        ],
        table=[["Step", "When"], ["Review", "every 3 months"]],
    )
    text = load_bytes(data, "plan.docx")[0].text
    assert text.startswith("# Hardship Plan")
    assert "## Reviews" in text and "Debt is frozen for 6 months." in text
    assert "| Step | When |" in text and "| Review | every 3 months |" in text


def test_csv_is_a_markdown_table() -> None:
    doc = load_bytes(b"region,outages\nNorth,12\nSouth,7\n", "outages.csv")[0]
    assert doc.text.splitlines()[0] == "| region | outages |"
    assert doc.metadata["content_type"] == "table" and doc.metadata["rows"] == 2


def test_xlsx_one_document_per_sheet(files: object) -> None:
    data = files.xlsx({"Bills": [["id", "amount"], [1, 20.5]], "Empty": [], "Regions": [["name"], ["North"]]})  # type: ignore[attr-defined]
    docs = load_bytes(data, "book.xlsx")
    assert [d.metadata["sheet"] for d in docs] == ["Bills", "Regions"]
    assert "| 1 | 20.5 |" in docs[0].text and docs[0].text.startswith("## Bills")


def test_json_and_jsonl_are_flattened() -> None:
    obj = {"plan": {"name": "Hardship", "months": 24, "tags": ["a", "b"]}, "items": [{"code": "E-101"}]}
    text = load_bytes(json.dumps(obj).encode(), "data.json")[0].text
    assert "plan.name: Hardship" in text and "plan.tags: a, b" in text and "items[0].code: E-101" in text
    jl = load_bytes(b'{"code": "E-101"}\n\n{"code": "E-204"}\n', "codes.jsonl")[0]
    assert jl.metadata["records"] == 2 and "code: E-204" in jl.text


def test_unknown_extension_raises_unless_mime_matches() -> None:
    with pytest.raises(UnsupportedFile):
        load_bytes(b"x", "archive.zip")
    doc = load_bytes(b"plain", "upload.bin", mime="text/plain; charset=utf-8")[0]
    assert doc.text == "plain"


def test_size_limit() -> None:
    with pytest.raises(FileTooLarge) as err:
        load_bytes(b"x" * 2048, "big.txt", max_mb=0.001)
    assert err.value.status_code == 413


def test_register_custom_loader() -> None:
    @register_loader(".eml", mimes=("message/rfc822",))
    def load_eml(data: bytes, source: str) -> list[Document]:
        return [Document(text=data.decode().upper(), source=source, metadata={"file_type": "eml"})]

    try:
        assert ".eml" in loaders.supported_extensions()
        assert load_bytes(b"hi", "mail.eml")[0].text == "HI"
    finally:
        loaders._BY_EXT.pop(".eml", None)
        loaders._BY_MIME.pop("message/rfc822", None)


def test_markdown_table_escapes_pipes_and_pads_rows() -> None:
    out = markdown_table([["a", "b"], ["x|y"], [None, None]])
    assert out.splitlines() == ["| a | b |", "|---|---|", "| x\\|y |  |"]
    assert markdown_table([]) == ""
