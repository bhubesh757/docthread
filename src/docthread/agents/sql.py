"""Read-only text-to-SQL tool (course branch 09).

The model writes SQL; we never trust it. Every statement is parsed with sqlglot and must be exactly one SELECT
over allowlisted tables, with no writes, ATTACH, PRAGMA or dangerous functions. LIMIT 200 is enforced, the
SQLite file is opened read-only (`mode=ro`), and a progress handler stops any query that runs longer than 5 s.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp

from docthread.core.errors import NotFound, ValidationFailed
from docthread.core.models import Chunk, Citation, Principal, ScoredChunk, Usage, sha256
from docthread.retrieval.llmcall import call_json

log = logging.getLogger(__name__)
logging.getLogger("sqlglot").setLevel(logging.ERROR)

MAX_ROWS = 200
TIMEOUT_S = 5.0
DEFAULT_TABLES = ("customers", "outages", "bills")
_FORBIDDEN = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.Command,
    exp.Pragma,
    exp.Attach,
    exp.Detach,
    exp.Merge,
    exp.Copy,
    exp.TruncateTable,
    exp.Transaction,
    exp.Commit,
    exp.Use,
)
_BAD_FUNCS = {"load_extension", "readfile", "writefile", "edit", "fts3_tokenizer", "sqlite_compileoption_get"}


class SQLRejected(ValidationFailed):
    code = "sql_rejected"


@dataclass
class SQLResult:
    sql: str
    columns: list[str]
    rows: list[list[Any]]
    answer: str
    tables: list[str]
    citations: list[Citation] = field(default_factory=list)
    chunks: list[ScoredChunk] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    truncated: bool = False


def validate_sql(sql: str, allowed: set[str], max_rows: int = MAX_ROWS) -> tuple[str, list[str]]:
    """Return (safe SQL with LIMIT enforced, referenced tables) or raise SQLRejected."""
    try:
        statements = [s for s in sqlglot.parse(sql, read="sqlite") if s is not None]
    except sqlglot.errors.ParseError as exc:
        raise SQLRejected("SQL could not be parsed") from exc
    if len(statements) != 1:
        raise SQLRejected("exactly one statement is allowed")
    tree = statements[0]
    if not isinstance(tree, exp.Select):
        raise SQLRejected(f"only SELECT is allowed, got {type(tree).__name__}")
    for node in tree.walk():
        if isinstance(node, _FORBIDDEN):
            raise SQLRejected(f"{type(node).__name__} is not allowed")
        if isinstance(node, exp.Anonymous) and str(node.name).lower() in _BAD_FUNCS:
            raise SQLRejected(f"function {node.name} is not allowed")
    ctes = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    tables: list[str] = []
    for t in tree.find_all(exp.Table):
        name = t.name.lower()
        if t.db and t.db.lower() != "main":
            raise SQLRejected(f"schema {t.db} is not allowed")
        if name in ctes:
            continue
        if name not in allowed:
            raise SQLRejected(f"table {t.name} is not allowed")
        if name not in tables:
            tables.append(name)
    limit = tree.args.get("limit")
    current = limit.expression if isinstance(limit, exp.Limit) else None
    if not (isinstance(current, exp.Literal) and current.is_int and int(current.this) <= max_rows):
        tree = tree.limit(max_rows)
    return tree.sql(dialect="sqlite"), tables


def run_readonly(
    path: Path, sql: str, timeout_s: float = TIMEOUT_S, max_rows: int = MAX_ROWS
) -> tuple[list[str], list[list[Any]], bool]:
    """Execute on a read-only connection with a wall-clock deadline."""
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=timeout_s)
    deadline = time.monotonic() + timeout_s
    conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
    try:
        cur = conn.execute(sql)
        rows = cur.fetchmany(max_rows + 1)
        cols = [d[0] for d in cur.description or []]
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc):
            raise SQLRejected(f"query stopped after {timeout_s:g} s") from exc
        raise SQLRejected(f"query failed: {exc}") from exc
    finally:
        conn.close()
    return cols, [list(r) for r in rows[:max_rows]], len(rows) > max_rows


def describe_rows(cols: list[str], rows: list[list[Any]], truncated: bool) -> str:
    """A short, deterministic natural-language answer (numbers come straight from the database)."""
    if not rows:
        return "The query returned no rows."
    if len(rows) == 1 and len(cols) == 1:
        return f"{cols[0].replace('_', ' ')}: {rows[0][0]}."
    shown = rows[:10]
    lines = [", ".join(f"{c}={v}" for c, v in zip(cols, r, strict=False)) for r in shown]
    more = (
        f" (showing {len(shown)} of {'200+' if truncated else len(rows)})"
        if len(rows) > len(shown) or truncated
        else ""
    )
    return f"Found {len(rows)}{'+' if truncated else ''} rows{more}: " + "; ".join(lines) + "."


class SQLTool:
    def __init__(self, c: Any) -> None:
        self.c = c

    # ------------------------------------------------------------------ databases
    def _main_db(self) -> Path | None:
        path = Path(getattr(self.c.settings, "sql_route_db", "./data/sample/brightvale.db"))
        if not path.exists() and getattr(self.c.settings, "is_mock", False):
            from docthread.agents.sql_seed import seed

            seed(path)  # demo data only, made up
        return path if path.exists() else None

    def _tenant_db(self, tenant_id: str) -> Path | None:
        try:
            from docthread.multimodal.tables import tenant_tables_db  # built by the multimodal owner
        except ImportError:
            return None
        try:
            p = tenant_tables_db(self.c, tenant_id)
        except Exception as exc:  # noqa: BLE001 - optional feature, never break the SQL route
            log.info("tenant tables unavailable: %s", exc)
            return None
        return Path(p) if p and Path(p).exists() else None

    @staticmethod
    def _tables(path: Path) -> dict[str, str]:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        finally:
            conn.close()
        return {str(n).lower(): str(s) for n, s in rows}

    def databases(self, principal: Principal) -> list[tuple[Path, dict[str, str]]]:
        """[(path, {table: create_sql})] the caller may query, allowlist applied."""
        out = []
        main = self._main_db()
        if main:
            allowed = {t.lower() for t in getattr(self.c.settings, "sql_allowed_tables", DEFAULT_TABLES)}
            out.append((main, {k: v for k, v in self._tables(main).items() if k in allowed}))
        tenant = self._tenant_db(principal.tenant_id)
        if tenant:
            out.append((tenant, self._tables(tenant)))
        return [(p, t) for p, t in out if t]

    def schema_text(self, principal: Principal) -> str:
        return "\n".join(sql for _, tables in self.databases(principal) for sql in tables.values())

    def table_names(self, principal: Principal) -> list[str]:
        return sorted({t for _, tables in self.databases(principal) for t in tables})

    # ------------------------------------------------------------------ run
    def run(self, question: str, principal: Principal) -> SQLResult:
        dbs = self.databases(principal)
        if not dbs:
            raise NotFound("no SQL database is configured (run: python -m docthread.agents.sql_seed)")
        data, usage = call_json(
            self.c,
            "sql@v1",
            "sql",
            {"question": question},
            schema="\n".join(s for _, t in dbs for s in t.values()),
        )
        raw = str((data or {}).get("sql") or "")
        if not raw:
            raise SQLRejected("the model did not return SQL")
        return self.execute(raw, principal, usage)

    def execute(self, raw_sql: str, principal: Principal, usage: Usage | None = None) -> SQLResult:
        dbs = self.databases(principal)
        allowed = {t for _, tables in dbs for t in tables}
        sql, tables = validate_sql(raw_sql, allowed)
        path = next((p for p, t in dbs if all(x in t for x in tables)), None)
        if path is None:
            raise SQLRejected("tables come from different databases")
        cols, rows, truncated = run_readonly(path, sql)
        answer = describe_rows(cols, rows, truncated)
        table_label = ", ".join(tables) or "query"
        text = f"SQL: {sql}\nResult: {answer}"
        cid = "t_" + sha256(f"{principal.tenant_id}|{sql}")[:12]
        chunk = Chunk(
            id=cid,
            text=text,
            source=f"{path.name}:{table_label}",
            tenant_id=principal.tenant_id,
            metadata={"origin": "sql", "tables": tables, "file_type": "sql"},
        )
        cite = Citation(chunk_id=cid, source=chunk.source, label=f"table {table_label}", quote=sql, score=1.0)
        return SQLResult(
            sql,
            cols,
            rows,
            answer,
            tables,
            [cite],
            [ScoredChunk(chunk=chunk, score=1.0, retriever="sql", rank=1)],
            usage or Usage(),
            truncated,
        )
