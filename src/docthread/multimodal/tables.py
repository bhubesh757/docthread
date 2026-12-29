"""Tables: find them in PDFs, render them as markdown chunks, and register CSV/XLSX files as SQL tables.

SQL tables live in one SQLite file per tenant, <data_dir>/tables/<tenant_id>.db, so a tenant's SQL route
can never read another tenant's rows. A catalog table `_docthread_tables` records each table's source file
and document groups, so the SQL route can hide tables the caller may not see.
"""

from __future__ import annotations

import io
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from docthread.core.errors import Forbidden, ValidationFailed
from docthread.core.models import Principal, sha256
from docthread.ingestion.loaders import csv_rows, markdown_table, xlsx_sheets

CATALOG_DDL = """
CREATE TABLE IF NOT EXISTS _docthread_tables (
    name TEXT PRIMARY KEY,
    source TEXT,
    groups TEXT,
    columns TEXT,
    row_count INTEGER,
    registered_by TEXT,
    registered_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""
MAX_ROWS = 200_000

# --------------------------------------------------------------------------- detection


_CELL = re.compile(r"\S+(?: \S+)*")


def _columns(line: str) -> list[str]:
    return [m.group(0) for m in _CELL.finditer(line.strip())]


def detect_text_tables(text: str, min_rows: int = 3, min_cols: int = 2) -> list[list[list[str]]]:
    """Heuristic for PDFs without pdfplumber: runs of >= min_rows lines that split into the same number
    (>= min_cols) of columns on gaps of two or more spaces."""
    tables: list[list[list[str]]] = []
    run: list[list[str]] = []
    for line in text.splitlines() + [""]:
        cols = _columns(line) if line.strip() else []
        if len(cols) >= min_cols and (not run or len(cols) == len(run[0])):
            run.append(cols)
            continue
        if len(run) >= min_rows:
            tables.append(run)
        run = [cols] if len(cols) >= min_cols else []
    return tables


def _layout_text(page: Any) -> str:
    try:
        return page.extract_text(extraction_mode="layout") or ""
    except TypeError:  # older pypdf
        return page.extract_text() or ""


def pdf_tables(data: bytes) -> list[tuple[int, list[list[Any]]]]:
    """(page, rows) for every table. pdfplumber (when installed) finds ruled tables; pages where it finds
    none fall back to the aligned-whitespace heuristic on pypdf's layout text."""
    try:
        import pdfplumber
    except ImportError:
        pdfplumber = None
    from pypdf import PdfReader

    ruled: dict[int, list[list[list[Any]]]] = {}
    if pdfplumber is not None:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for i, page in enumerate(pdf.pages, start=1):
                found = [r for r in (page.extract_tables() or []) if len(r) >= 2 and max(map(len, r)) >= 2]
                if found:
                    ruled[i] = found
    out: list[tuple[int, list[list[Any]]]] = []
    for i, page in enumerate(PdfReader(io.BytesIO(data)).pages, start=1):
        tables = ruled.get(i) or detect_text_tables(_layout_text(page))
        out += [(i, rows) for rows in tables]
    return out


def table_markdown(rows: list[list[Any]]) -> str:
    return markdown_table(rows)


# --------------------------------------------------------------------------- SQL registration


def _safe_tenant(tenant_id: str) -> str:
    return tenant_id if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", tenant_id) else "t_" + sha256(tenant_id)[:16]


def tenant_tables_db(c: Any, tenant_id: str) -> Path:
    """Path of the tenant's SQLite tables file (its folder is created; the file appears on first write)."""
    path = Path(c.settings.data_dir) / "tables" / f"{_safe_tenant(tenant_id)}.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def sql_name(name: str, prefix: str = "t") -> str:
    base = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_") or prefix
    if base[0].isdigit():
        base = f"{prefix}_{base}"
    if base.startswith("_docthread") or base.startswith("sqlite"):
        base = f"{prefix}_{base}"
    return base[:60]


def _normalise(rows: list[Any]) -> tuple[list[str], list[list[Any]]]:
    if not rows:
        raise ValidationFailed("table has no rows")
    if isinstance(rows[0], dict):
        header = list(dict.fromkeys(k for r in rows for k in r))
        body = [[r.get(h) for h in header] for r in rows]
    else:
        header = [str(h) if h is not None else "" for h in rows[0]]
        body = [list(r) for r in rows[1:]]
    cols: list[str] = []
    for i, h in enumerate(header):
        col = sql_name(h, "col") if h.strip() else f"col{i + 1}"
        while col in cols:
            col += "_"
        cols.append(col)
    width = len(cols)
    body = [(r + [None] * width)[:width] for r in body if any(v not in (None, "") for v in r)]
    return cols, body[:MAX_ROWS]


def _coerce(v: Any) -> Any:
    """Numbers become int/float; codes with leading zeros ("007") and everything else stay text."""
    if v is None or isinstance(v, int | float):
        return v
    s = str(v).strip()
    if s == "":
        return None
    plain = s.replace(",", "") if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", s) else s
    if re.fullmatch(r"-?(0|[1-9]\d*)", plain):
        return int(plain)
    if re.fullmatch(r"-?(0|[1-9]\d*)\.\d+([eE]-?\d+)?", plain):
        return float(plain)
    return s


def _col_type(values: list[Any]) -> str:
    vals = [v for v in values if v is not None]
    if vals and all(isinstance(v, int) and not isinstance(v, bool) for v in vals):
        return "INTEGER"
    if vals and all(isinstance(v, int | float) and not isinstance(v, bool) for v in vals):
        return "REAL"
    return "TEXT"


def register_table(
    c: Any,
    principal: Principal,
    name: str,
    rows: list[Any],
    *,
    source: str | None = None,
    groups: list[str] | None = None,
) -> dict[str, Any]:
    """Create or replace table `name` in the caller's tenant database. `rows` is a list of dicts, or a list
    of lists whose first row is the header. Returns {table, columns, rows, db}."""
    if principal.role not in ("owner", "admin", "member"):
        raise Forbidden("your role cannot register tables")
    table = sql_name(name)
    cols, body = _normalise(rows)
    body = [[_coerce(v) for v in r] for r in body]
    types = [_col_type([r[i] for r in body]) for i in range(len(cols))]
    path = tenant_tables_db(c, principal.tenant_id)
    col_sql = ", ".join(f'"{col}" {typ}' for col, typ in zip(cols, types, strict=True))
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(CATALOG_DDL)
        conn.execute(f'DROP TABLE IF EXISTS "{table}"')
        conn.execute(f'CREATE TABLE "{table}" ({col_sql})')
        conn.executemany(f'INSERT INTO "{table}" VALUES ({", ".join("?" * len(cols))})', body)  # nosec B608
        conn.execute(
            "INSERT OR REPLACE INTO _docthread_tables (name, source, groups, columns, row_count, registered_by)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (table, source, ",".join(groups or ["public"]), ",".join(cols), len(body), principal.user_id),
        )
    return {"table": table, "columns": cols, "rows": len(body), "db": str(path)}


def list_tables(c: Any, principal: Principal) -> list[dict[str, Any]]:
    path = tenant_tables_db(c, principal.tenant_id)
    if not path.exists():
        return []
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(CATALOG_DDL)
        rows = conn.execute(
            "SELECT name, source, groups, columns, row_count FROM _docthread_tables ORDER BY name"
        ).fetchall()
    visible = set(principal.visible_groups())
    admin = principal.role in ("owner", "admin")
    return [
        {"table": n, "source": s, "groups": g.split(","), "columns": cols.split(","), "rows": rc}
        for n, s, g, cols, rc in rows
        if admin or set(g.split(",")) & visible
    ]


def register_file_tables(
    c: Any, principal: Principal, data: bytes, source: str, file_type: str, groups: list[str]
) -> list[dict[str, Any]]:
    """CSV -> one table named after the file; XLSX -> one table per sheet (<file>_<sheet>)."""
    stem = Path(source).stem
    if file_type == "csv":
        return [register_table(c, principal, stem, csv_rows(data), source=source, groups=groups)]
    out = []
    for sheet, rows in xlsx_sheets(data):
        if len(rows) >= 2:
            out.append(register_table(c, principal, f"{stem}_{sheet}", rows, source=source, groups=groups))
    return out
