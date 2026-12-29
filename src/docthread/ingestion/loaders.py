"""File loaders: bytes in, a list of `Document`s out.

Loaders are looked up by file extension first, then by MIME type. Add your own with the decorator:

    from docthread.ingestion.loaders import register_loader

    @register_loader(".eml", mimes=("message/rfc822",))
    def load_eml(data: bytes, source: str) -> list[Document]:
        return [Document(text=decode_text(data), source=source, metadata={"file_type": "eml"})]

A loader must not touch the network or the disk; it only parses the bytes it is given.
"""

from __future__ import annotations

import csv
import io
import json
import zipfile
from collections.abc import Callable, Iterable
from html.parser import HTMLParser
from pathlib import PurePosixPath
from typing import Any
from xml.etree import ElementTree as ET  # noqa: S405 - stdlib expat does not resolve external entities

from docthread.core.errors import UnsupportedFile, ValidationFailed
from docthread.core.models import Document

LoaderFn = Callable[[bytes, str], list[Document]]

_BY_EXT: dict[str, LoaderFn] = {}
_BY_MIME: dict[str, LoaderFn] = {}
_TYPE_BY_EXT: dict[str, str] = {}


class FileTooLarge(ValidationFailed):
    status_code = 413
    code = "file_too_large"


def register_loader(
    *extensions: str, mimes: Iterable[str] = (), file_type: str | None = None
) -> Callable[[LoaderFn], LoaderFn]:
    """Register `fn` for the given extensions (".md") and MIME types. Later registrations win."""

    def deco(fn: LoaderFn) -> LoaderFn:
        for ext in extensions:
            key = ext.lower() if ext.startswith(".") else "." + ext.lower()
            _BY_EXT[key] = fn
            _TYPE_BY_EXT[key] = file_type or key.lstrip(".")
        for mime in mimes:
            _BY_MIME[mime.lower()] = fn
        return fn

    return deco


def supported_extensions() -> list[str]:
    return sorted(_BY_EXT)


def extension(filename: str) -> str:
    return PurePosixPath(filename.replace("\\", "/")).suffix.lower()


def file_type_of(filename: str) -> str:
    ext = extension(filename)
    return _TYPE_BY_EXT.get(ext, ext.lstrip(".") or "unknown")


def get_loader(filename: str, mime: str | None = None) -> LoaderFn:
    fn = _BY_EXT.get(extension(filename))
    if fn is None and mime:
        fn = _BY_MIME.get(mime.split(";")[0].strip().lower())
    if fn is None:
        raise UnsupportedFile(
            f"no loader for '{filename}'",
            details={"extension": extension(filename), "supported": supported_extensions()},
        )
    return fn


def check_size(data: bytes, max_mb: float | None) -> None:
    if max_mb is not None and len(data) > max_mb * 1024 * 1024:
        raise FileTooLarge(f"file is larger than {max_mb} MB", details={"bytes": len(data), "max_mb": max_mb})


def load_bytes(
    data: bytes, filename: str, *, mime: str | None = None, max_mb: float | None = None
) -> list[Document]:
    """Parse `data` with the loader for `filename`. Every Document gets metadata `file_type`."""
    check_size(data, max_mb)
    fn = get_loader(filename, mime)
    try:
        docs = fn(data, filename)
    except (UnsupportedFile, ValidationFailed):
        raise
    except Exception as exc:  # noqa: BLE001 - any parser error means the file is unreadable
        raise UnsupportedFile(f"could not parse '{filename}': {type(exc).__name__}") from exc
    ftype = file_type_of(filename) if extension(filename) in _BY_EXT else "unknown"
    for d in docs:
        d.metadata.setdefault("file_type", ftype)
    return docs


# --------------------------------------------------------------------------- helpers


def decode_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _cell(v: Any) -> str:
    if v is None:
        return ""
    return str(v).replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def markdown_table(rows: list[list[Any]]) -> str:
    """Render rows (first row is the header) as a GitHub-style markdown table."""
    rows = [r for r in rows if any(_cell(v) for v in r)]
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    norm = [[_cell(v) for v in r] + [""] * (width - len(r)) for r in rows]
    head = [h or f"col{i + 1}" for i, h in enumerate(norm[0])]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(r) + " |" for r in norm[1:]]
    return "\n".join(lines)


# --------------------------------------------------------------------------- built-ins


@register_loader(".md", ".markdown", mimes=("text/markdown", "text/x-markdown"), file_type="md")
def load_markdown(data: bytes, source: str) -> list[Document]:
    return [Document(text=decode_text(data), source=source, metadata={"file_type": "md"})]


@register_loader(".txt", ".text", ".log", mimes=("text/plain",), file_type="txt")
def load_text(data: bytes, source: str) -> list[Document]:
    return [Document(text=decode_text(data), source=source, metadata={"file_type": "txt"})]


@register_loader(".pdf", mimes=("application/pdf",))
def load_pdf(data: bytes, source: str) -> list[Document]:
    """One Document per page with text; metadata `page` is 1-based."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        raise UnsupportedFile(f"'{source}' is password protected")
    out = []
    for i, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            out.append(Document(text=text, source=source, metadata={"file_type": "pdf", "page": i}))
    return out


class _HTMLText(HTMLParser):
    SKIP = frozenset({"script", "style", "noscript", "template", "svg", "head"})
    BLOCK = frozenset(
        {
            "p",
            "div",
            "br",
            "li",
            "tr",
            "section",
            "article",
            "table",
            "ul",
            "ol",
            "pre",
            "blockquote",
            "header",
            "footer",
            "main",
            "nav",
        }
    )
    HEAD = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self._in_title = True
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.HEAD:
            self.parts.append("\n\n" + "#" * self.HEAD[tag] + " ")
        elif tag in self.BLOCK:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag in self.SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in self.HEAD or tag in ("p", "div", "section", "article", "table", "ul", "ol"):
            self.parts.append("\n\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        if self._skip:
            return
        self.parts.append(data)

    def text(self) -> str:
        raw = "".join(self.parts)
        lines = [" ".join(line.split()) for line in raw.splitlines()]
        out: list[str] = []
        for line in lines:
            if line or (out and out[-1]):
                out.append(line)
        return "\n".join(out).strip()


@register_loader(".html", ".htm", mimes=("text/html", "application/xhtml+xml"), file_type="html")
def load_html(data: bytes, source: str) -> list[Document]:
    p = _HTMLText()
    p.feed(decode_text(data))
    p.close()
    meta: dict[str, Any] = {"file_type": "html"}
    if p.title.strip():
        meta["title"] = " ".join(p.title.split())
    return [Document(text=p.text(), source=source, metadata=meta)]


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx_par(p: ET.Element) -> str:
    text = "".join(
        (t.text or "") if t.tag == _W + "t" else "\t" if t.tag == _W + "tab" else "\n"
        for t in p.iter()
        if t.tag in (_W + "t", _W + "tab", _W + "br")
    )
    style = p.find(f"{_W}pPr/{_W}pStyle")
    val = (style.get(_W + "val") or "") if style is not None else ""
    if val.lower().startswith("heading") and val[-1:].isdigit() and text.strip():
        return "#" * int(val[-1]) + " " + text.strip()
    if val.lower() == "title" and text.strip():
        return "# " + text.strip()
    return text


def _docx_table(tbl: ET.Element) -> str:
    rows = []
    for tr in tbl.iter(_W + "tr"):
        rows.append([" ".join(_docx_par(p) for p in tc.iter(_W + "p")).strip() for tc in tr.iter(_W + "tc")])
    return markdown_table(rows)


@register_loader(".docx", mimes=("application/vnd.openxmlformats-officedocument.wordprocessingml.document",))
def load_docx(data: bytes, source: str) -> list[Document]:
    """Read word/document.xml straight from the zip: paragraphs, headings (as #) and tables (as markdown)."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        info = zf.getinfo("word/document.xml")
        if info.file_size > 200 * 1024 * 1024:  # zip-bomb guard
            raise UnsupportedFile("document.xml is too large")
        root = ET.fromstring(zf.read(info))  # noqa: S314 - expat rejects external entities  # nosec B314
    body = root.find(_W + "body")
    blocks: list[str] = []
    for el in list(body) if body is not None else []:
        if el.tag == _W + "p":
            blocks.append(_docx_par(el))
        elif el.tag == _W + "tbl":
            blocks.append(_docx_table(el))
    text = "\n\n".join(b.strip() for b in blocks if b.strip())
    return [Document(text=text, source=source, metadata={"file_type": "docx"})]


def csv_rows(data: bytes) -> list[list[str]]:
    text = decode_text(data)
    try:
        dialect: Any = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return [row for row in csv.reader(io.StringIO(text), dialect)]


@register_loader(".csv", ".tsv", mimes=("text/csv", "text/tab-separated-values"), file_type="csv")
def load_csv(data: bytes, source: str) -> list[Document]:
    rows = csv_rows(data)
    return [
        Document(
            text=markdown_table(rows),
            source=source,
            metadata={"file_type": "csv", "content_type": "table", "rows": max(0, len(rows) - 1)},
        )
    ]


def xlsx_sheets(data: bytes) -> list[tuple[str, list[list[Any]]]]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        return [(ws.title, [list(r) for r in ws.iter_rows(values_only=True)]) for ws in wb.worksheets]
    finally:
        wb.close()


@register_loader(".xlsx", mimes=("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",))
def load_xlsx(data: bytes, source: str) -> list[Document]:
    """One Document per sheet, rendered as a markdown table under a '## <sheet>' heading."""
    out = []
    for i, (name, rows) in enumerate(xlsx_sheets(data), start=1):
        table = markdown_table(rows)
        if table:
            out.append(
                Document(
                    text=f"## {name}\n\n{table}",
                    source=source,
                    metadata={
                        "file_type": "xlsx",
                        "content_type": "table",
                        "sheet": name,
                        "section": name,
                        "page": i,
                        "rows": max(0, len(rows) - 1),
                    },
                )
            )
    return out


def _flatten(value: Any, prefix: str = "") -> list[str]:
    if isinstance(value, dict):
        out: list[str] = []
        for k, v in value.items():
            out += _flatten(v, f"{prefix}.{k}" if prefix else str(k))
        return out
    if isinstance(value, list):
        if all(not isinstance(v, dict | list) for v in value):
            return [f"{prefix}: {', '.join(map(str, value))}"]
        out = []
        for i, v in enumerate(value):
            out += _flatten(v, f"{prefix}[{i}]")
        return out
    return [f"{prefix}: {value}" if prefix else str(value)]


@register_loader(".json", mimes=("application/json",))
def load_json(data: bytes, source: str) -> list[Document]:
    """Flatten to 'a.b[0].c: value' lines so keys stay next to their values in every chunk."""
    obj = json.loads(decode_text(data))
    return [Document(text="\n".join(_flatten(obj)), source=source, metadata={"file_type": "json"})]


@register_loader(".jsonl", ".ndjson", mimes=("application/x-ndjson", "application/jsonl"), file_type="jsonl")
def load_jsonl(data: bytes, source: str) -> list[Document]:
    records = []
    for line in decode_text(data).splitlines():
        if line.strip():
            records.append("; ".join(_flatten(json.loads(line))))
    return [
        Document(
            text="\n\n".join(records), source=source, metadata={"file_type": "jsonl", "records": len(records)}
        )
    ]
