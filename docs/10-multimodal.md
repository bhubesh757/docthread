# 10 - Multimodal: tables, images and spreadsheets as SQL

Real documents are not only paragraphs. DocThread turns PDF tables into markdown-table chunks, describes PDF images
with a vision model, and loads CSV/Excel files into a per-tenant SQL database for exact numeric questions.

## Where this sits

```mermaid
flowchart LR
    PDF[PDF bytes] --> TXT[page text<br/>loaders.load_pdf]
    PDF --> TAB[tables<br/>pdfplumber or whitespace heuristic]
    PDF --> IMG[images<br/>pypdf page.images]
    IMG -->|DOCTHREAD_VISION_ENABLED| VLM[c.llm task describe_image]
    TAB --> CH[chunks content_type=table]
    VLM --> CI[chunks content_type=image]
    CSV[CSV / XLSX] --> MD[markdown-table chunks]
    CSV --> SQL[(tables/&lt;tenant&gt;.db<br/>register_table)]
    SQL --> ROUTE[SQL route<br/>agents/sql.py]
```

## Why

- **Tables flatten badly.** PDF text extraction turns a table into a stream of numbers; "how many outages in
  the South?" then matches nothing. A markdown table keeps the header next to each value.
- **Figures carry facts.** Charts and diagrams are invisible to text search unless someone describes them.
- **Numbers want SQL.** "Total overdue amount by region" is an aggregation. Vector search returns similar rows;
  SQL returns the right number. Registering spreadsheets as tables lets the agent's SQL route answer exactly.

## How it works in DocThread

1. **PDF extras** - `Ingestor.prepare` calls `docthread.multimodal.pdf.extract_pdf_extras(c, data, source)` for every
   PDF. It returns extra `Document`s and warnings; a damaged table or image only adds a warning.
2. **Tables** - `docthread.multimodal.tables.pdf_tables(data)`:
   - with `pdfplumber` installed, `page.extract_tables()` finds ruled tables (lines between cells);
   - on pages where it finds none (or without pdfplumber), `detect_text_tables` reads pypdf's layout text and
     looks for 3+ consecutive lines that split into the same number (2+) of columns on gaps of two or more
     spaces.
   Each table becomes a chunk with markdown text, metadata `content_type="table"`, `page`, `table_index`.
3. **Images** - `image_documents` lists images with pypdf. With `DOCTHREAD_VISION_ENABLED=false` (default) it only
   warns `N image(s) not described`. When enabled, `describe_image` sends an OpenAI-style multi-part message
   (`text` + `image_url` data URL) to `c.llm.complete(..., task="describe_image")` and stores
   `[Figure on page N] <description>` as a chunk with `content_type="image"`. Images over 4 MB are skipped and
   at most `max_images_per_document` (20) are described per file. In mock mode the FakeLLM returns an offline
   description so the flow is testable.
4. **Spreadsheets as SQL** - after a CSV or XLSX is committed, `register_file_tables` calls
   `register_table(c, principal, name, rows, source=..., groups=...)`:
   - writes into `<data_dir>/tables/<tenant_id>.db` (`tenant_tables_db(c, tenant_id)` returns the path), so a
     tenant's SQL can never touch another tenant's rows;
   - table name from the file (and sheet) name via `sql_name` ("Outages 2026.csv" -> `outages_2026`);
   - column types inferred (`INTEGER`, `REAL`, `TEXT`); codes with leading zeros ("007") stay text;
   - a catalog table `_docthread_tables` records source, groups, columns and row count; `list_tables(c, principal)`
     hides tables from groups the caller is not in. The SQL route (`docthread.agents.sql.SQLTool`) opens the file
     read-only.
5. **GraphRAG (concept)** - plain RAG retrieves chunks that look like the question. GraphRAG first extracts
   *entities* (Brightvale Energy, Revenue Protection team, E-317) and *relations* (E-317 -> escalated to ->
   Revenue Protection) from every chunk, stores them as a graph, and at question time walks the graph: "Which
   teams handle errors that can lead to a meter replacement?" needs two hops that no single chunk contains.
   Community summaries (clusters of related entities summarised by an LLM) also answer "global" questions such
   as "what are the main themes in these policies?". The cost is an LLM call per chunk at ingestion and a graph
   store to run. `docthread.multimodal.graph.extract_entities(c, text)` is the first step: it asks the LLM (task
   `chat`) for JSON entities and relations and falls back to capitalised phrases offline.

## Configuration

| Setting | Default | Meaning |
|---|---|---|
| `DOCTHREAD_VISION_ENABLED` | `false` | describe PDF images with the LLM |
| `DOCTHREAD_LLM_MODEL` | `gpt-4o-mini` | must be a vision-capable model when vision is on |
| `DOCTHREAD_DATA_DIR` | `./.docthread` | `tables/<tenant>.db` lives here |
| `DOCTHREAD_REGISTER_TABLES` (proposed) | `true` | load CSV/XLSX into the tenant SQL db |
| `DOCTHREAD_MAX_IMAGES_PER_DOCUMENT` (proposed) | `20` | cap on vision calls per PDF |

## Try it

```bash
printf 'region,outages\nNorth,12\nSouth,7\n' > /tmp/outages.csv
export DOCTHREAD_DATA_DIR=/tmp/docthread-mm DOCTHREAD_DATABASE_URL=sqlite:////tmp/docthread-mm/docthread.db
PYTHONPATH=src python3 -m docthread.cli ingest /tmp/outages.csv
python3 -c "import sqlite3; print(sqlite3.connect('/tmp/docthread-mm/tables/default.db').execute('SELECT SUM(outages) FROM outages').fetchone())"
```
Expected: the ingest prints one result with `"source": "outages.csv"` and `"file_type": "csv"`, and the last
command prints `(19,)`
(`default` is the CLI's default tenant id; use `--tenant` to change it).

## Tests

```bash
python3 -m pytest tests/unit/ingestion/test_ingest_multimodal.py -q
```
Covers the whitespace table heuristic, PDF tables with and without pdfplumber (a PDF is generated in the test),
table chunks in the index, vision on/off, broken image extraction, `register_table` types and catalog, group
visibility, per-tenant files, CSV/XLSX auto-registration and the offline entity extractor.

## Production notes

- **Vision costs money and time**: one LLM call per image. Keep the cap, and run large PDFs through the job queue.
- **Vision providers**: the message uses OpenAI's multi-part format. Anthropic's format differs
  (`{"type": "image", "source": {...}}`); the provider adapter must translate it before vision works there.
- **Table heuristics** can mistake two-column page layouts for tables. Table chunks are added next to the page
  text, never instead of it, so a false table costs a little index space, not lost text.
- **SQL safety**: the SQL route must open the tenant db read-only and validate statements (sqlglot) - never give
  the model a writable connection. Tables over 200,000 rows are truncated at registration.
- **Images may contain PII** (scanned IDs, signatures). Descriptions go through the same PII policy as text.

## Build on it

- [ ] Add an OCR loader for scanned PDFs (pytesseract) and compare with the vision description.
- [ ] Store `extract_entities` output in a `graph_edges` table and add a "related entities" tool to the agent.
- [ ] Keep the table header in every chunk when a big table is split across chunks.

## Course mapping

Covers the **multimodal** branch of the DocuMind course (krishnaik06/AIsystemdesign): tables, images and
structured data in RAG, plus a conceptual introduction to GraphRAG.
