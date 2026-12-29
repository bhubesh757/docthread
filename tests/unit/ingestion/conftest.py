"""Fixtures for ingestion and multimodal tests: containers, principals and generated PDF/DOCX/XLSX files."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable
from typing import Any

import pytest

from docthread.config import Settings
from docthread.container import DocThread
from docthread.core.models import Principal


@pytest.fixture
def make_container(tmp_path: Any) -> Callable[..., DocThread]:
    def _make(**overrides: Any) -> DocThread:
        base: dict[str, Any] = dict(
            env="test",
            mode="mock",
            data_dir=str(tmp_path),
            database_url="sqlite:///:memory:",
            vector_store="memory",
            queue_backend="inline",
            cache_enabled=False,
        )
        base.update(overrides)
        injected = base.pop("inject", {})
        return DocThread(Settings(**base), **injected)

    return _make


@pytest.fixture
def c(make_container: Callable[..., DocThread]) -> DocThread:
    return make_container()


@pytest.fixture
def member() -> Principal:
    return Principal(user_id="u1", tenant_id="t1", role="member", groups=["public"])


@pytest.fixture
def crew_member() -> Principal:
    return Principal(user_id="u2", tenant_id="t1", role="member", groups=["field-crew"])


@pytest.fixture
def admin() -> Principal:
    return Principal(user_id="a1", tenant_id="t1", role="admin", groups=[])


@pytest.fixture
def viewer() -> Principal:
    return Principal(user_id="v1", tenant_id="t1", role="viewer", groups=["public"])


@pytest.fixture
def other_tenant() -> Principal:
    return Principal(user_id="x1", tenant_id="t2", role="admin", groups=[])


# --------------------------------------------------------------------------- file builders


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def make_pdf(pages: list[list[tuple[float, float, str]]]) -> bytes:
    """A minimal valid PDF. Each page is a list of (x, y, text) items drawn in Helvetica 11pt."""
    objs: list[bytes] = []
    n_pages = len(pages)
    page_ids = [4 + 2 * i for i in range(n_pages)]
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{p} 0 R" for p in page_ids)
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode())
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for i, items in enumerate(pages):
        content = "".join(f"BT /F1 11 Tf {x} {y} Td ({_esc(t)}) Tj ET\n" for x, y, t in items).encode()
        objs.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {page_ids[i] + 1} 0 R "
            f"/Resources << /Font << /F1 3 0 R >> >> >>".encode()
        )
        objs.append(b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"endstream")
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for n, body in enumerate(objs, start=1):
        offsets.append(out.tell())
        out.write(f"{n} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def text_pdf(page_texts: list[str]) -> bytes:
    return make_pdf([[(72, 720 - 16 * i, line) for i, line in enumerate(t.splitlines())] for t in page_texts])


_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _p(text: str, style: str | None = None) -> str:
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{ppr}<w:r><w:t>{text}</w:t></w:r></w:p>"


def make_docx(paragraphs: list[tuple[str, str | None]], table: list[list[str]] | None = None) -> bytes:
    body = "".join(_p(t, s) for t, s in paragraphs)
    if table:
        rows = "".join(
            "<w:tr>" + "".join(f"<w:tc>{_p(cell)}</w:tc>" for cell in r) + "</w:tr>" for r in table
        )
        body += f"<w:tbl>{rows}</w:tbl>"
    doc = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f"<w:document {_W}><w:body>{body}</w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0"?><Types '
            'xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
        )
        zf.writestr("word/document.xml", doc)
    return buf.getvalue()


def make_xlsx(sheets: dict[str, list[list[Any]]]) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture
def files() -> Any:
    class Files:
        pdf = staticmethod(text_pdf)
        raw_pdf = staticmethod(make_pdf)
        docx = staticmethod(make_docx)
        xlsx = staticmethod(make_xlsx)

    return Files


MD = b"""# Brightvale handbook

## Billing
Bills are due 21 days after the issue date. The late fee is capped at 25 dollars per bill.

## Outages
A SEV1 outage means more than 10,000 customers are without power. Crews are dispatched within 30 minutes.
"""


@pytest.fixture
def md_bytes() -> bytes:
    return MD
