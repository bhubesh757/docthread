from __future__ import annotations

import sqlite3

import pytest

from docthread.agents.calculator import CalculatorError, extract_expression, format_number, safe_eval
from docthread.agents.sql import SQLRejected, SQLTool, describe_rows, run_readonly, validate_sql
from docthread.agents.sql_seed import COUNTS, main, seed
from docthread.agents.web import (
    DuckDuckGoSearch,
    FakeWebSearch,
    TavilySearch,
    build_web_search,
    parse_ddg_html,
    to_chunks,
    web_chunks,
)
from docthread.config import Settings
from docthread.core.errors import NotFound
from docthread.core.models import Principal

ALLOWED = {"customers", "outages", "bills"}
ME = Principal(user_id="u1", tenant_id="t1")


# ---------------------------------------------------------------- calculator
@pytest.mark.parametrize(
    ("expr", "value"),
    [
        ("1 + 2 * 3", 7),
        ("(1 + 2) * 3", 9),
        ("7 // 2", 3),
        ("7 % 4", 3),
        ("2 ** 10", 1024),
        ("2^3", 8),
        ("-4 + abs(-3)", -1),
        ("sqrt(16)", 4),
        ("round(2.567, 2)", 2.57),
        ("max(1, 9, 3) - min(4, 2)", 7),
        ("10 / 4", 2.5),
    ],
)
def test_calculator_values(expr, value):
    assert safe_eval(expr) == value


@pytest.mark.parametrize(
    "bad",
    [
        "__import__('os').system('id')",
        "open('/etc/passwd')",
        "(1).__class__",
        "x + 1",
        "lambda: 1",
        "[1, 2]",
        "9 ** 9 ** 9",
        "2 ** 1000",
        "1 / 0",
        "sqrt(-1)",
        "1" * 201,
        "'a' * 3",
        "True + 1",
        "",
        "max(*[1, 2])",
        "abs(x=1)",
    ],
)
def test_calculator_rejects_unsafe(bad):
    with pytest.raises(CalculatorError):
        safe_eval(bad)


def test_calculator_extracts_expression():
    assert extract_expression("What is (12 + 3) * 4?") == "(12 + 3) * 4"
    assert extract_expression("hello there") is None
    assert format_number(1234567) == "1,234,567" and format_number(0.5) == "0.5"


# ---------------------------------------------------------------- SQL validator
@pytest.mark.parametrize(
    "bad",
    [
        "DROP TABLE bills",
        "UPDATE bills SET amount = 0",
        "DELETE FROM bills",
        "INSERT INTO bills VALUES (1)",
        "SELECT 1; DROP TABLE bills",
        "SELECT * FROM bills; SELECT * FROM outages",
        "ATTACH DATABASE 'x.db' AS x",
        "PRAGMA table_info(bills)",
        "SELECT * FROM secrets",
        "SELECT * FROM sqlite_master",
        "SELECT * FROM other.bills",
        "SELECT load_extension('x')",
        "CREATE TABLE x (a int)",
        "VACUUM",
        "SELECT * FROM bills JOIN users ON 1 = 1",
        "not sql at all ((",
        "SELECT * FROM pragma_table_info('bills')",
    ],
)
def test_sql_validator_rejects(bad):
    with pytest.raises(SQLRejected):
        validate_sql(bad, ALLOWED)


def test_sql_validator_accepts_and_limits():
    sql, tables = validate_sql("select region, count(*) n from outages group by region", ALLOWED)
    assert sql.endswith("LIMIT 200") and tables == ["outages"]
    assert validate_sql("SELECT * FROM bills LIMIT 5", ALLOWED)[0].endswith("LIMIT 5")
    assert validate_sql("SELECT * FROM bills LIMIT 9999", ALLOWED)[0].endswith("LIMIT 200")
    cte, t = validate_sql("WITH o AS (SELECT * FROM outages) SELECT COUNT(*) FROM o", ALLOWED)
    assert t == ["outages"] and "LIMIT 200" in cte


# ---------------------------------------------------------------- seed + execution
def test_seed_is_deterministic(tmp_path):
    a, b = seed(tmp_path / "a.db"), seed(tmp_path / "b.db")
    for table, n in COUNTS.items():
        with sqlite3.connect(a) as ca, sqlite3.connect(b) as cb:
            assert ca.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == n
            assert (
                ca.execute(f"SELECT * FROM {table}").fetchall()
                == cb.execute(f"SELECT * FROM {table}").fetchall()
            )
    with sqlite3.connect(a) as conn:
        assert {r[0] for r in conn.execute("SELECT DISTINCT region FROM outages")} <= {
            "North",
            "South",
            "East",
            "West",
            "Central",
        }
        assert {r[0] for r in conn.execute("SELECT DISTINCT status FROM bills")} == {
            "paid",
            "overdue",
            "disputed",
        }
    assert main([str(tmp_path / "c.db")]) == 0


def test_readonly_connection_and_timeout(tmp_path):
    db = seed(tmp_path / "b.db")
    with pytest.raises(SQLRejected):
        run_readonly(db, "DELETE FROM bills")  # even if validation were bypassed, the file is read-only
    slow = "WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM r) SELECT COUNT(*) FROM r"
    with pytest.raises(SQLRejected, match="stopped"):
        run_readonly(db, slow, timeout_s=0.2)
    cols, rows, truncated = run_readonly(db, "SELECT id FROM bills", max_rows=200)
    assert cols == ["id"] and len(rows) == 200 and truncated


def _tool(tmp_path, **kw):
    from docthread_agents_samples import build_container

    return SQLTool(build_container(tmp_path, **kw))


def test_sql_tool_answers_with_citation(tmp_path):
    tool = _tool(tmp_path)  # mock mode seeds the demo db on first use
    res = tool.run("How many outages per region?", ME)
    assert res.tables == ["outages"] and len(res.rows) == 5
    assert res.citations[0].chunk_id == res.chunks[0].chunk.id and res.citations[0].label == "table outages"
    assert res.answer.startswith("Found 5 rows")
    assert tool.run("How many customers are there?", ME).answer == "customers: 200."
    assert tool.table_names(ME) == ["bills", "customers", "outages"]
    with pytest.raises(SQLRejected):
        tool.run("tell me a joke", ME)  # FakeLLM falls back to sqlite_master, which is not allowlisted


def test_sql_tool_missing_db_in_live_mode(tmp_path):
    from docthread_agents_samples import build_container

    c = build_container(tmp_path, mode="live", llm_provider="fake", embedding_provider="hash")
    with pytest.raises(NotFound):
        SQLTool(c).run("How many outages?", ME)


def test_sql_tool_uses_tenant_tables(tmp_path, monkeypatch):
    import sys
    import types

    tenant_db = tmp_path / "tenant.db"
    with sqlite3.connect(tenant_db) as conn:
        conn.execute("CREATE TABLE meters (id INTEGER, model TEXT)")
        conn.execute("INSERT INTO meters VALUES (1, 'BV-100')")
    mod = types.ModuleType("docthread.multimodal.tables")
    mod.tenant_tables_db = lambda c, tenant_id: tenant_db if tenant_id == "t1" else None
    monkeypatch.setitem(sys.modules, "docthread.multimodal.tables", mod)
    tool = _tool(tmp_path)
    assert "meters" in tool.table_names(ME)
    assert tool.execute("SELECT model FROM meters", ME).rows == [["BV-100"]]
    assert "meters" not in tool.table_names(Principal(user_id="x", tenant_id="t2"))


def test_describe_rows():
    assert describe_rows([], [], False) == "The query returned no rows."
    assert describe_rows(["n"], [[3]], False) == "n: 3."


# ---------------------------------------------------------------- web
def test_fake_web_search_and_chunks():
    ws = build_web_search(Settings(env="test", mode="mock"))
    assert isinstance(ws, FakeWebSearch)
    results = ws.search("storm warning wind", 2)
    assert len(results) == 2 and "Storm" in results[0].title
    chunks = to_chunks(results, "t1", "storm warning")
    assert chunks[0].chunk.metadata["origin"] == "web" and chunks[0].chunk.tenant_id == "t1"
    assert chunks[0].chunk.id.startswith("w_")


def test_build_web_search_live(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    live = Settings(env="test", mode="live")
    assert isinstance(build_web_search(live), DuckDuckGoSearch)
    monkeypatch.setenv("TAVILY_API_KEY", "test-key-not-real")
    assert isinstance(build_web_search(live), TavilySearch)


def test_parse_duckduckgo_html():
    page = (
        '<div><a rel="nofollow" class="result__a" '
        'href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa'
        '&amp;rut=x">Example <b>A</b></a><a class="result__snippet" href="#">Snippet &amp; more</a></div>'
    )
    [r] = parse_ddg_html(page)
    assert r.title == "Example A" and r.url == "https://example.com/a" and r.snippet == "Snippet & more"


def test_tavily_uses_http(monkeypatch):
    import httpx
    import respx

    with respx.mock:
        respx.post("https://api.tavily.com/search").mock(
            return_value=httpx.Response(
                200, json={"results": [{"title": "T", "url": "https://example.com", "content": "C"}]}
            )
        )
        [r] = TavilySearch("k").search("q")
    assert (r.title, r.url, r.snippet) == ("T", "https://example.com", "C")


def test_web_chunks_never_raise():
    from docthread.core.errors import ProviderError

    class Broken:
        def search(self, q, k):
            raise ProviderError("down")

    class C:
        web_search = Broken()

    assert web_chunks(C(), "q", "t1") == []
