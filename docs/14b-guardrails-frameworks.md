# 14b - Guardrail frameworks: hand-built rules, NeMo Guardrails, Llama Guard and safety models

DocThread ships hand-built guardrails (doc 14) behind one small interface, so you can add or swap in NVIDIA NeMo
Guardrails, Llama Guard or another safety model without touching the ask pipeline.

## Where this sits

```mermaid
flowchart TB
    P[AskPipeline<br/>src/docthread/agents/graph.py] --> PORT{{GuardrailsPort<br/>check_input / screen_retrieved / check_output}}
    PORT --> H[Guardrails<br/>hand-built rules<br/>src/docthread/guardrails/engine.py]
    PORT --> N[NemoGuardrails<br/>Colang rails + built-in second line<br/>src/docthread/guardrails/nemo.py]
    PORT --> L[your adapter<br/>Llama Guard / ShieldGemma /<br/>Prompt Guard / cloud moderation]
    H -. classifier hook .-> L
```

## Why

No single guard is enough. Rules are fast, free, explainable and deterministic (easy to test in CI) but only
catch what someone thought of. Model-based guards generalise to paraphrases and new languages but add latency,
cost, and their own failure modes. Production systems layer them: cheap rules first, a model for what remains,
and hard access controls (ABAC, read-only tools, budgets) underneath that hold even when both miss.

| Option | What it is | Strengths | Weaknesses | Typical latency |
|---|---|---|---|---|
| Hand-built rules (DocThread default) | Weighted regex rules + de-obfuscation, PII regexes, lexical grounding | No model, no network, under 1 ms, every decision explainable, unit-testable | Misses novel phrasings; lists need upkeep; lexical grounding is crude | < 1 ms |
| NVIDIA NeMo Guardrails | Open-source framework; "rails" written in Colang plus YAML; input, dialog, retrieval and output rails; can call self-check prompts, Llama Guard, Presidio, fact-checking | Rich policy language; topic control and dialog flows; many built-in integrations | Extra LLM calls per request; Colang learning curve; heavier dependency | 100-800 ms (one LLM call per rail) |
| Llama Guard (Meta) | Open-weights safety classifier LLM; labels a prompt or response as safe or unsafe with hazard categories | Strong on harmful-content categories; self-hostable on vLLM / Ollama | Focus is harmful content, not prompt injection; needs a GPU for speed | 50-300 ms on GPU |
| Prompt Guard / small injection classifiers | Small encoder models (for example Meta Prompt Guard, ProtectAI deberta prompt-injection) that score injection and jailbreak likelihood | Fast on CPU, made for injection specifically | English-centric; can be fooled; must be thresholded on your data | 10-50 ms CPU |
| ShieldGemma (Google) and similar | Open safety classifiers for policy categories | Self-hostable, several sizes | Same limits as Llama Guard for injection | 50-300 ms |
| Cloud moderation (OpenAI moderation, Azure AI Content Safety Prompt Shields, AWS Bedrock Guardrails) | Managed APIs | Nothing to host; Prompt Shields targets injection | Data leaves your network; vendor lock-in; cost per call | 50-200 ms + network |

## How it works in DocThread

1. **The contract** is `GuardrailsPort` in `src/docthread/core/contracts.py`: `check_input(text, principal) ->
   GuardResult`, `screen_retrieved(chunks) -> chunks`, `check_output(answer, chunks) -> Answer`. Anything that
   implements these three methods can be `c.guards`.
2. **Classifier hook** (smallest change): `Guardrails(c, classifier=fn)` where `fn(text)` returns a probability
   that the text is an attack. The probability joins the rule weights in the noisy-OR score (doc 14). Example
   with a local Prompt Guard style model served by any HTTP endpoint:

   ```python
   import httpx
   from docthread.guardrails.engine import Guardrails

   def prompt_guard(text: str) -> float:
       r = httpx.post("http://safety:8080/classify", json={"text": text}, timeout=0.5)
       return float(r.json()["injection"])          # 0..1

   c.guards = Guardrails(c, classifier=prompt_guard)  # or pass guards= to DocThread(...)
   ```

   Timeouts and errors return 0.0 inside `analyze`, so an outage of the safety model never blocks users; the
   rules keep working.
3. **Llama Guard via the LLM hook**: set `DOCTHREAD_GUARD_LLM_CLASSIFIER=true` and point a second OpenAI-compatible
   model at Llama Guard on vLLM or Ollama (`ollama run llama-guard3`). `Guardrails._llm_classifier` sends the
   text with a "reply with JSON attack_probability" instruction; for Llama Guard's native "safe/unsafe" output,
   write a classifier function that maps `unsafe` to 1.0.
4. **NeMo Guardrails adapter** (`src/docthread/guardrails/nemo.py`, class `NemoGuardrails`):
   - `pip install nemoguardrails`, create a config folder (`config.yml` with your model and
     `rails: input: flows: [self check input]`, plus `prompts.yml` with the self-check prompt).
   - `NemoGuardrails(c, "/etc/docthread/rails")` loads `LLMRails(RailsConfig.from_path(path))` lazily.
   - `check_input` runs DocThread's built-in rules first (cheap, and they redact PII before anything is sent to a
     model), then NeMo's **input** rails; a refusal reply ("I'm sorry, I can't respond to that") becomes a block
     with category `nemo_rail`.
   - `screen_retrieved` and `check_output` use the built-in engine; `delegate_output=True` also runs NeMo's
     **output** rails on the answer.
5. **Swapping in the container**: today `src/docthread/container.py` builds `Guardrails(c)`. The proposed change
   below adds `DOCTHREAD_GUARD_BACKEND=builtin|nemo`. Until it lands, inject by hand: `DocThread(settings,
   guards=NemoGuardrails(...))` (container overrides are plain attributes).

## Configuration

| Setting | Default | Meaning |
|---|---|---|
| `DOCTHREAD_GUARD_BACKEND` | `builtin` | `builtin` or `nemo` (proposed) |
| `DOCTHREAD_NEMO_CONFIG_PATH` | unset | NeMo Guardrails config folder (proposed) |
| `DOCTHREAD_GUARD_LLM_CLASSIFIER` | `false` | Use the LLM as a classifier (proposed) |
| `DOCTHREAD_GUARD_BLOCK_THRESHOLD` | `0.6` | Score that blocks, rules + classifier combined (proposed) |

Proposed container wiring:

```python
@cached_property
def guards(self) -> Any:
    if not self.settings.guardrails_enabled:
        from docthread.core.contracts import NullGuardrails
        return NullGuardrails()
    if getattr(self.settings, "guard_backend", "builtin") == "nemo":
        from docthread.guardrails.nemo import NemoGuardrails
        return NemoGuardrails(self)
    from docthread.guardrails.engine import Guardrails
    return Guardrails(self)
```

## Try it

Compare a backend on the same red-team set (no NeMo install needed for the fake rails):

```bash
cd /home/user/docthread
PYTHONPATH=src python3 - <<'EOF'
from docthread.config import Settings
from docthread.container import DocThread
from docthread.guardrails.engine import Guardrails
from docthread.guardrails.redteam import evaluate, load_cases
c = DocThread(Settings(env="test", mode="mock", database_url="sqlite:///:memory:"))
cases = load_cases()
rules = evaluate(Guardrails(c), cases)
paranoid = evaluate(Guardrails(c, classifier=lambda t: 0.7 if "?" in t else 0.0), cases)
print("rules only     ", rules["detection_rate"], rules["false_alarm_rate"])
print("noisy classifier", paranoid["detection_rate"], paranoid["false_alarm_rate"])
EOF
```

Expected: the rules alone keep false alarms at 0.0; the deliberately bad classifier (it flags every question
mark) pushes the false-alarm rate far above the 10% gate. That is exactly what the CI gate is for: a new model
must earn its place on your data before it is switched on.

```text
rules only      1.0 0.0
noisy classifier 1.0 0.8095
```

## Tests

`tests/unit/guardrails/test_guard_nemo.py` runs the adapter with a fake `LLMRails` (input rail block, built-in
rules short-circuiting before NeMo is called, output delegation, missing config error).
`tests/unit/guardrails/test_guard_engine.py::test_classifier_hook` covers the classifier hook and a classifier
that raises.

## Production notes

- Put model-based guards **after** the free rules and PII redaction: you pay for fewer calls and you never send
  raw personal data to a safety model.
- Give the safety call a strict timeout (300-500 ms) and fail open for input checks only when ABAC and tool
  permissions are solid; fail closed for tenants that require it.
- Re-run `python -m docthread.guardrails.redteam` with the new backend and compare false-alarm rates before you
  switch; publish the numbers in the pull request.
- Log the classifier score in the trace so you can tune the threshold later from real traffic.
- Keep the safety model's version pinned; a silent upgrade can change false-alarm rates overnight.

## Build on it

- [ ] Write a `LlamaGuardClassifier` that calls Ollama's `/api/chat` with `llama-guard3` and maps "unsafe" to 1.0.
- [ ] Add a NeMo `config.yml` under `deploy/` with the self-check input rail and test it with `nemoguardrails chat`.
- [ ] Add `--backend nemo` to the red-team runner so CI can compare both backends on one set.

## Course mapping

Extends branch 14 (guardrails) of the DocuMind RAG course by krishnaik06/AIsystemdesign with a framework
comparison and pluggable adapters.
