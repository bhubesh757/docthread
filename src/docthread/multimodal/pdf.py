"""Extra Documents from a PDF besides its page text: tables (as markdown) and image descriptions."""

from __future__ import annotations

import base64
import io
import logging
from typing import Any

from docthread.core.models import Document
from docthread.multimodal.tables import pdf_tables, table_markdown

log = logging.getLogger("docthread.multimodal")

MAX_IMAGE_BYTES = 4 * 1024 * 1024


def extract_pdf_extras(c: Any, data: bytes, source: str) -> tuple[list[Document], list[str]]:
    """Return (documents, warnings). Never raises for a damaged table or image; it warns instead."""
    docs: list[Document] = []
    warnings: list[str] = []
    try:
        docs += table_documents(data, source)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"table extraction failed: {type(exc).__name__}")
    try:
        img_docs, img_warn = image_documents(c, data, source)
        docs += img_docs
        warnings += img_warn
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"image extraction failed: {type(exc).__name__}")
    return docs, warnings


def table_documents(data: bytes, source: str) -> list[Document]:
    out = []
    for n, (page, rows) in enumerate(pdf_tables(data), start=1):
        md = table_markdown(rows)
        if md:
            out.append(
                Document(
                    text=md,
                    source=source,
                    metadata={"file_type": "pdf", "page": page, "content_type": "table", "table_index": n},
                )
            )
    return out


def _page_images(data: bytes) -> list[tuple[int, str, bytes]]:
    from pypdf import PdfReader

    out = []
    for i, page in enumerate(PdfReader(io.BytesIO(data)).pages, start=1):
        try:
            for img in page.images:
                out.append((i, img.name, img.data))
        except Exception as exc:  # noqa: BLE001 - unsupported image filters are common
            log.debug("could not read images on page %s: %s", i, exc)
    return out


def image_documents(c: Any, data: bytes, source: str) -> tuple[list[Document], list[str]]:
    images = _page_images(data)
    if not images:
        return [], []
    if not getattr(c.settings, "vision_enabled", False):
        return [], [f"{len(images)} image(s) not described: set DOCTHREAD_VISION_ENABLED=true to describe them"]
    limit = int(getattr(c.settings, "max_images_per_document", 20))
    docs, warnings = [], []
    for page, name, raw in images[:limit]:
        if len(raw) > MAX_IMAGE_BYTES:
            warnings.append(f"image {name} on page {page} is too large to describe")
            continue
        text = describe_image(c, raw, source=source, page=page, name=name)
        if text:
            docs.append(
                Document(
                    text=text,
                    source=source,
                    metadata={"file_type": "pdf", "page": page, "content_type": "image", "image": name},
                )
            )
    if len(images) > limit:
        warnings.append(f"only the first {limit} images were described")
    return docs, warnings


def _mime(raw: bytes) -> str:
    if raw.startswith(b"\x89PNG"):
        return "image/png"
    if raw[:2] == b"\xff\xd8":
        return "image/jpeg"
    return "application/octet-stream"


def describe_image(c: Any, raw: bytes, *, source: str, page: int, name: str = "") -> str:
    """Ask the vision model for a factual description. Messages use the OpenAI-style multi-part content."""
    url = f"data:{_mime(raw)};base64,{base64.b64encode(raw).decode()}"
    prompt = (
        "Describe this figure from a business document for search: what it shows, every label, number "
        "and trend you can read. Do not guess values you cannot read."
    )
    messages: list[Any] = [
        {"role": "system", "content": "You describe images for a document search index."},
        {
            "role": "user",
            "content": [{"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": url}}],
        },
    ]
    res = c.llm.complete(
        messages, task="describe_image", meta={"source": source, "page": page, "image": name}, max_tokens=400
    )
    return f"[Figure on page {page}] {res.text.strip()}" if res.text.strip() else ""
