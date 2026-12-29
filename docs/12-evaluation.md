# 12 - Evaluation

Measure retrieval and answer quality on a golden question set, and stop a release when the scores drop.

## Where this sits

```mermaid
flowchart LR
  G[data/eval/golden.jsonl] --> R[run_eval]
  S[data/sample/docs] -->|ingest once into tenant 'eval'| I[c.ingestor]
  R --> RT[c.retriever.retrieve: ranked sources]
  R --> P[c.pipeline.ask: the real answer]
  RT --> M1[hit rate, recall, precision, MRR, nDCG]
  P --> M2[faithfulness, relevance, judge correctness, refusal accuracy]
  M1 --> REP[JSON + markdown report, EVAL_SCORE gauges]
  M2 --> REP
  REP --> GATE[gate: exit 1 below thresholds]
  GATE --> CI[CI ai-gates job]
  REP --> GRAF[Grafana: AI Quality and Safety]
```

## Why

Unit tests prove code paths; they cannot tell you whether answers got worse after a prompt, chunking or model
change. An evaluation set does: the same questions every time, with known right sources and reference answers,
plus questions that *must* be refused. If the numbers drop, the change does not ship.

## How it works in DocThread

1. **The golden set** `data/eval/golden.jsonl` has one JSON object per line:
   `id, question, expected_sources, reference_answer, must_refuse, groups, tags`. It holds 38 made-up questions
   over the Brightvale sample docs: 25 ordinary ones, 4 for the `field-crew` group, 8 unanswerable ones
   (`must_refuse: true`, `expected_sources: []`) and 1 access-control check (`abac-01`): a field-crew question
   asked by a public-only member, which must be refused. `groups` is the asker's groups (default
   `["public", "field-crew"]`). `docthread.evaluation.dataset.load_dataset()` validates every line with the
   `EvalItem` model (an answerable item without sources, or a must-refuse item with sources, is rejected).
2. **An isolated tenant.** `runner.ensure_eval_corpus(c)` checks `c.store.iter_chunks("eval")`; if empty it calls
   `c.ingestor.ingest_path(file, Principal(tenant_id="eval", role="admin", ...), groups=...)` for each sample doc.
   Groups come from `source_groups` in `data/eval/thresholds.yaml` (field-crew-safety.md -> `field-crew`).
   Real tenants are never touched.
3. **Retrieval metrics** (`metrics.py`). For each answerable question, `c.retriever.retrieve(question,
   c.search_filter(principal), k=k)` returns chunks; DocThread keeps the *source names* in rank order, removing
   repeats (`dedupe`), and compares them with `expected_sources`:
   - `hit_rate_at_k`: 1 if any expected source is in the top k.
   - `recall_at_k`: share of expected sources found in the top k.
   - `precision_at_k`: share of returned top-k sources that are expected (divides by what was returned).
   - `reciprocal_rank` / `mrr`: 1 / rank of the first right source, averaged.
   - `ndcg_at_k`: rewards right sources near the top: `sum(1/log2(rank+1))` divided by the best possible.
4. **Answer metrics.** `c.pipeline.ask(question, principal, options={"top_k": k})` gives the real `Answer`.
   - `is_refusal`: the `refused` flag or an "I don't know" style phrase.
   - `faithfulness`: share of answer sentences whose content words are at least 50% present in one cited chunk
     (cited chunk text is read with `c.store.get(ids, "eval")`). Measures "no made-up sentences".
   - `answer_relevance`: share of the question's content words that the answer mentions.
   - Correctness: `judge.judge_correctness` renders prompt `judge@v1` and calls `c.llm.complete(task="judge")`.
     Offline the FakeLLM scores by word overlap with `reference_answer`; a real model reads the prompt.
     A failing judge scores `None`, never a fake pass.
   - `refusal_accuracy`: share of must-refuse questions that were refused; `false_refusal_rate`: share of
     answerable questions wrongly refused.
5. **The report.** `run_eval(c, dataset="golden", k=5)` returns a dict with `summary`, `by_tag` and one row per
   question, writes `report-<run_id>.json` and `.md` plus `latest.json`/`latest.md` under `$DOCTHREAD_DATA_DIR/eval/`,
   and sets the Prometheus gauge `docthread_eval_score{metric=...}` for each summary metric. `list_runs(c)` lists past
   reports for `GET /v1/eval/runs`.
6. **The gate.** `python -m docthread.evaluation.gate` reads thresholds from `data/eval/thresholds.yaml`, lets flags
   override them (`--min-hit-rate 0.8 --min-faithfulness 0.7 --min-refusal 0.8`, also `--min-mrr`,
   `--max-false-refusal`...), runs the eval (or reads `--report file.json`), prints the markdown, appends it to
   the GitHub job summary, and exits `0` pass, `1` below threshold, `2` the eval could not run.
7. **Synthetic questions.** `synthetic.generate_dataset(c, tenant_id="eval", limit=20)` writes one question per
   chunk. A real model gets a JSON prompt; offline (or if the reply is unusable) a deterministic template is used
   (`template_question`), so the same chunks always give the same set. Save with `dataset.save_dataset`, review by
   hand, then copy good questions into the golden set.
8. **RAGAS (optional).** `ragas_adapter.to_ragas_rows(report)` converts rows to RAGAS columns and
   `ragas_evaluate(rows)` runs it after `pip install ragas datasets`. It needs a real LLM, so it never runs in CI.

## Configuration

| Setting / file | Default | Meaning |
|---|---|---|
| `data/eval/thresholds.yaml` | hit 0.8, faithfulness 0.7, refusal 0.8, MRR 0.5, false refusal max 0.4 | Gate thresholds |
| `DOCTHREAD_EVAL_DIR` | `data/eval` (repo) or `/app/data/eval` (image) | Where datasets and thresholds live |
| `DOCTHREAD_EVAL_DOCS_DIR` | `data/sample/docs` | Corpus seeded into the eval tenant |
| `DOCTHREAD_DATA_DIR` | `./.docthread` | Reports go to `$DOCTHREAD_DATA_DIR/eval/` |
| `DOCTHREAD_MODE` | `mock` | `live` evaluates your real model |

## Try it

```bash
make eval
# or
python -m docthread.evaluation.gate --min-hit-rate 0.8 --min-faithfulness 0.7 --min-refusal 0.8 --markdown eval.md
```

Expected output (numbers vary with your retriever settings):

```
| Metric | Score |
|---|---|
| Hit rate@k | 1.000 |
| Faithfulness | 1.000 |
| Refusal accuracy | 1.000 |
...
eval gate: PASS
```

Gate an existing report without re-running: `python -m docthread.evaluation.gate --report .docthread/eval/latest.json`.
From Python: `from docthread.evaluation import run_eval; run_eval(c)["summary"]`.

## Tests

`python3 -m pytest tests/unit/evaluation -q`

- `test_eval_metrics.py`: every formula with hand-computed cases (for example nDCG with hits at ranks 2 and 4) and
  Hypothesis property tests (scores stay in 0..1, recall never drops as k grows).
- `test_eval_dataset.py`: the golden set's shape (at least 30 items, 6 must-refuse, 3 field-crew, sources exist).
- `test_eval_gate.py`, `test_eval_judge_synthetic.py`, `test_eval_runner.py`: gate exit codes, judge failures, deterministic
  synthetic questions, a full run on fakes, the ABAC refusal and guardrail blocks counted as refusals.
- `test_eval_e2e.py` (marker `integration`): the full golden run on the real container.

## Production notes

- Mock mode checks the pipeline wiring, not your model. Run `DOCTHREAD_MODE=live` evals in staging for model changes.
- The overlap-based faithfulness is cheap and deterministic; it can miss paraphrases. Add RAGAS or a judge for
  live runs if you need semantic faithfulness.
- Keep the golden set small and sharp (30-200 items). Add every confirmed bad answer from feedback.
- Do not put real customer questions with personal data into the golden set.

## Build on it

- [ ] Add five questions about your own documents, including two that must be refused.
- [ ] Add a `--min-correctness` threshold to `thresholds.yaml` and see how the judge behaves offline.
- [ ] Generate 20 synthetic questions, review them, keep the good ones.
- [ ] Schedule a nightly live eval in staging and alert on `DocThreadEvalScoreDrop`.

## Course mapping

Covers the evaluation branch of the krishnaik06/AIsystemdesign DocuMind course (retrieval metrics, LLM-as-judge,
golden datasets), extended with refusal accuracy, access-control questions and a CI quality gate.
