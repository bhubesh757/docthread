# 02 - Ingestion: loaders, chunking, PII scanning and the Ingestor

Ingestion turns a file (PDF, Word, Excel, CSV, HTML, Markdown, text, JSON) into small, searchable, permission-
labelled chunks in the vector store and the BM25 index. It is the only code path in DocThread that writes an index.

## Where this sits

```mermaid
flowchart LR
    U[upload / folder / job] --> P[permission + group check]
    P --> L[loader<br/>by extension or MIME]
    L --> H{sha256 changed?}
    H -->|no| SKIP[skipped]
    H -->|yes| X[PDF extras<br/>tables, images]
    X --> PII[PII scan<br/>off / redact / reject]
    PII -->|reject| STOP[422 pii_rejected<br/>nothing stored]
    PII --> C[chunker<br/>fixed / recursive / markdown / semantic]
    C --> E[embed in batches<br/>with contextual header]
    E --> D[delete old chunks<br/>store + BM25]
    D --> W[upsert store + BM25]
    W --> R[documents table<br/>originals store<br/>cache invalidation]
```

## Why

- **Garbage in, garbage out.** Retrieval can only find what ingestion stored well. Clean text, sensible chunk
  sizes and good metadata (page, section) matter more than the choice of vector database.
- **Chunks, not files.** A model can only read a few thousand tokens of context, and a vector for a 40-page file
  is a blur. Chunks of a few hundred tokens give sharp vectors and precise citations.
- **Security starts here.** Every chunk carries `tenant_id` and `groups`; search filters on them. PII and secrets
  are removed before anything is written, because you cannot "un-index" a leaked card number from backups.
- **Idempotent re-runs.** Uploading the same file twice must not duplicate chunks; uploading a new version must
  remove the old chunks first, or answers would quote the outdated text.

## How it works in DocThread

1. **Entry point** - `docthread.ingestion.pipeline.Ingestor(c)`, available as `c.ingestor`.
   - `ingest_bytes(data, filename, principal, groups=None, metadata=None, *, mime=None)` -> `IngestResult`
   - `ingest_path(path, principal, groups=None)` walks a folder (hidden files and unsupported types skipped)
   - `delete_source(source, principal)`, `reindex(principal, sources=None)`, `stale_sources(principal)`
   - `list_documents(principal)`, `get_document(source, principal, include_chunks=False)` for the API.
2. **Permissions** - `require_writer` allows `owner`, `admin` and `member`; a `viewer` gets `Forbidden` (403).
   `resolve_groups` lets members label a document only with groups they belong to, plus `public`; admins may use
   any group. A member also cannot overwrite or delete a document whose groups they do not all belong to
   (`can_manage`).
3. **Loader** - `docthread.ingestion.loaders.get_loader(filename, mime)` picks a parser by extension, then by MIME
   type, else raises `UnsupportedFile` (415). `check_size` enforces `DOCTHREAD_MAX_UPLOAD_MB` (413).
   Built-ins in `loaders.py`:
   | Type | Function | Notes |
   |---|---|---|
   | .md .txt | `load_markdown`, `load_text` | UTF-8 (BOM ok), falls back to cp1252 |
   | .pdf | `load_pdf` | pypdf, one Document per page, metadata `page` (1-based) |
   | .html .htm | `load_html` | stdlib `html.parser`; drops script/style/noscript; headings become `#` |
   | .docx | `load_docx` | reads `word/document.xml` from the zip; headings become `#`, tables become markdown |
   | .csv .tsv | `load_csv` | markdown table, dialect sniffed |
   | .xlsx | `load_xlsx` | openpyxl, one Document per sheet rendered as a markdown table |
   | .json .jsonl | `load_json`, `load_jsonl` | flattened to `a.b[0].c: value` lines |
4. **Your own loader** - register it with the decorator, anywhere that is imported at start-up:
   ```python
   from docthread.core.models import Document
   from docthread.ingestion.loaders import decode_text, register_loader

   @register_loader(".eml", mimes=("message/rfc822",))
   def load_eml(data: bytes, source: str) -> list[Document]:
       return [Document(text=decode_text(data), source=source, metadata={"file_type": "eml"})]
   ```
   A loader only parses bytes. It must not read other files or call the network.
5. **Dedupe** - the file's `sha256` is compared with the `documents` row for the same tenant and source. Same
   hash and same groups -> `skipped: true`. A change of groups re-ingests, so permissions follow the label.
6. **PDF extras** - for PDFs `docthread.multimodal.pdf.extract_pdf_extras` adds table chunks and (when vision is on)
   image descriptions. See [docs/10-multimodal.md](10-multimodal.md).
7. **PII scan** - `docthread.ingestion.pii.apply_policy(text, policy)` on every Document, before chunking and before
   any write. Details below.
8. **Chunking** - `docthread.ingestion.chunking.chunker_from_container(c)` builds the strategy from settings. Every
   chunk is an exact slice of the text (`TextChunk.start/end`), so a citation quote is always real text.
   - `fixed`: packs words into windows of `chunk_size` tokens with `chunk_overlap` tokens repeated.
   - `recursive` (default): splits on blank lines, then lines, then sentences, then words - only where a piece
     is still too big - and packs pieces back together.
   - `markdown`: `markdown_sections` splits on headings (ignoring `#` inside code fences) and keeps the heading
     path as metadata `section`, for example `Billing policy > Late payments`. Each section is then chunked
     recursively.
   - `semantic`: embeds each sentence with `c.embedder` and starts a new chunk where the similarity to the next
     sentence is in the lowest `breakpoint_percentile` percent (25 by default).
   Sizes are tokens counted by `docthread.core.text.count_tokens` (about 4 characters per token).
9. **Metadata stamp** - each `Chunk` gets `tenant_id, groups, file_type, page, section, content_hash,
   ingested_at, chunk_index, content_type` plus your own `metadata` (reserved keys cannot be overridden).
   The id is `c_` + 12 hex of `sha256(tenant|source|index|text)` (`chunk_id`).
10. **Contextual header** - the text sent to the embedder is `Source: billing-policy.md | Section: Late fees`
    + the chunk (`contextual_text`). The stored text stays the original, so answers quote the document, while
    the vector also "knows" which document and section it came from.
11. **Embedding** - `_embed` calls `c.embedder.embed` in batches of `DOCTHREAD_EMBEDDING_BATCH_SIZE`.
12. **Write (commit)** - only after embedding succeeded: delete the source's old chunks from `c.store` and
    `c.bm25`, upsert the new ones, upsert the `documents` row, save the original bytes to
    `<data_dir>/originals/<tenant>/<sha256>` (used by `reindex` and the job worker), register CSV/XLSX as SQL
    tables, invalidate `c.cache` for the tenant, and update metrics `docthread_ingest_chunks_total` and
    `docthread_documents`. If the embedder fails, the old version stays searchable.
13. **Reindex and staleness** - `reindex` re-reads the stored originals with the current settings (new chunk
    size, new embedding model). `stale_sources` lists documents whose `updated_at` is older than
    `DOCTHREAD_STALE_AFTER_DAYS`.

### PII scanner

`docthread.ingestion.pii.PIIScanner` finds, in priority order (an earlier type wins when two overlap):

| Type | What | Validation |
|---|---|---|
| PRIVATE_KEY | `-----BEGIN ... PRIVATE KEY-----` blocks | - |
| AWS_KEY | `AKIA...` / `ASIA...` access key ids | - |
| SECRET | `api_key=...`, `token: ...`, `password=...`, `Bearer ...` | value at least 8/16 chars |
| EMAIL | email addresses | - |
| CARD | 13-19 digit card numbers with spaces or dashes | Luhn checksum |
| IBAN | international bank account numbers | ISO 13616 mod-97 |
| AADHAAR | 12-digit Indian Aadhaar numbers | Verhoeff checksum |
| SSN | US social security numbers | excludes 000, 666, 9xx |
| PAN | Indian PAN (`ABCPE1234F`) | 4th letter is a valid holder type |
| PHONE | E.164 (`+44 ...`), Indian mobiles, US `(555) 123-4567` | - |
| IPV4 | dotted IPv4 addresses | each octet 0-255 |

Checksums cut false positives: a random 16-digit order number fails Luhn about 9 times in 10.
Policies: `off` (no scan), `redact` (replace with `[REDACTED:EMAIL]` etc.), `reject` (raise `PIIRejected`, 422,
with counts only). Matched values are never logged or returned. Metric: `docthread_pii_detections_total{type,action}`.

## Configuration

| Setting | Default | Meaning |
|---|---|---|
| `DOCTHREAD_CHUNK_STRATEGY` | `markdown` | `fixed`, `recursive`, `markdown`, `semantic` |
| `DOCTHREAD_CHUNK_SIZE` | `400` | max tokens per chunk |
| `DOCTHREAD_CHUNK_OVERLAP` | `60` | tokens repeated between neighbouring chunks |
| `DOCTHREAD_MAX_UPLOAD_MB` | `25` | bigger files get 413 |
| `DOCTHREAD_PII_POLICY` | `redact` | `off`, `redact`, `reject` |
| `DOCTHREAD_EMBEDDING_BATCH_SIZE` | `64` | texts per embedder call |
| `DOCTHREAD_STALE_AFTER_DAYS` | `90` | age that counts as stale |
| `DOCTHREAD_DATA_DIR` | `./.docthread` | holds `originals/` and `tables/` |
| `DOCTHREAD_CONTEXTUAL_HEADERS` (proposed) | `true` | add the Source/Section header to the embedded text |
| `DOCTHREAD_KEEP_ORIGINALS` (proposed) | `true` | keep original bytes for reindex |
| `DOCTHREAD_REGISTER_TABLES` (proposed) | `true` | register CSV/XLSX as SQL tables |
| `DOCTHREAD_SEMANTIC_BREAKPOINT_PERCENTILE` (proposed) | `25` | semantic chunker sensitivity |

"Proposed" settings are read with `getattr(settings, name, default)`; until they are added to `config.py`
the default applies.

## Try it

Run from the repo root (mock mode, offline):

```bash
export DOCTHREAD_DATA_DIR=/tmp/docthread-try DOCTHREAD_DATABASE_URL=sqlite:////tmp/docthread-try/docthread.db
PYTHONPATH=src python3 -m docthread.cli ingest data/sample/docs
```
Expected: a JSON list with five entries like
`{"source": "billing-policy.md", "chunks": 1, "skipped": false, "pii_found": {}, "pii_action": "none", ...}`.
Run it again and every entry says `"skipped": true` with warning `"unchanged content; skipped"`.

Compare chunking strategies:
```bash
python3 scripts/compare_chunking.py --size 40 --overlap 8 --k 1
```
Expected (numbers are from the offline hash embedder):
```
strategy   chunks mean tokens hit rate
--------------------------------------
fixed          28        36.4      40%
recursive      33        27.0      40%
markdown       33        25.8      60%
semantic       35        24.3      60%
```
With the defaults (`--size 120 --k 3`) every strategy finds all five answers; small chunks and `k=1` show the
difference: heading-aware chunks keep the answer next to its context.

See the PII scanner:
```bash
PYTHONPATH=src python3 -c "from docthread.ingestion.pii import PIIScanner; \
print(PIIScanner().redact('Call +91 98765 43210 or mail asha@example.com. Card 4111 1111 1111 1111.'))"
```
Expected: `('Call [REDACTED:PHONE] or mail [REDACTED:EMAIL]. Card [REDACTED:CARD].', {'PHONE': 1, 'EMAIL': 1, 'CARD': 1})`

## Tests

```bash
python3 -m pytest tests/unit/ingestion -q
```
- `test_ingest_loaders.py` - every loader, with PDF/DOCX/XLSX files generated inside the test (`conftest.py`).
- `test_ingest_chunking.py` - size limits, exact slices, overlap, heading paths, semantic breaks, and a
  Hypothesis property test that the chunks of any text cover every non-space character.
- `test_ingest_pii.py` - Luhn, Verhoeff, IBAN, each type, false positives, policies, metrics.
- `test_ingest_pipeline.py` - dedupe, delete-before-reindex, embed failure keeps the old version, group
  permissions, PII reject stores nothing, tenant isolation, reindex from originals, stale sources, batches.

## Production notes

- **Originals hold raw data.** `<data_dir>/originals` keeps the uploaded bytes (after the PII policy accepted
  them) so `reindex` can work. Under `redact` the original still contains the PII; put the data dir on an
  encrypted volume, back it up like a database, and set a retention policy. Set `DOCTHREAD_KEEP_ORIGINALS=false` if
  you cannot store originals (reindex then reports "original not found").
- **Scanned PDFs** have no text layer; pypdf returns nothing and the result warns `no text extracted`. Add an
  OCR loader (for example Tesseract) with `register_loader` if you need them.
- **Large files** are parsed in memory. Keep `DOCTHREAD_MAX_UPLOAD_MB` modest and send big batches through the job
  queue (doc 17) so the API stays responsive.
- **Concurrency.** One process serialises writes with a lock. Several API pods writing the same source at the
  same moment can interleave; route ingestion through workers if that matters.
- **Zip bombs / XML attacks.** The DOCX loader refuses a `document.xml` over 200 MB and uses the stdlib XML
  parser, which does not fetch external entities.
- **PII limits.** Regexes miss names, addresses and free-form secrets. Treat the scanner as a safety net, not a
  guarantee; `reject` is the right policy for regulated tenants.

## Build on it

- [ ] Write a loader for `.pptx` (slides are XML inside a zip, like `.docx`) and register it.
- [ ] Add a `UK_NINO` (National Insurance number) rule to `pii.py` with tests for valid and invalid values.
- [ ] Run `scripts/compare_chunking.py` with your own documents and questions; pick a strategy per tenant.
- [ ] Make `ingest_path` read `groups` from a `.docthread-groups` file in each folder.

## Course mapping

Covers the **ingestion** branch of the DocuMind course (krishnaik06/AIsystemdesign): document loaders, chunking
strategies, metadata and incremental updates, extended with PII scanning, contextual headers and
permission-aware writes.
