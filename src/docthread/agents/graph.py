"""The ask pipeline (course branches 05, 08, 09) as a LangGraph StateGraph.

    start -> budget -> input_guard -> cache_lookup --hit--> remember -> record
                                          | miss
                                        memory -> route -> documents | sql | web | calculator | chat | agent
                                          -> output_check -> cache_put -> remember -> record

`ask()` runs the graph and returns an Answer. `stream()` runs the same graph with LangGraph's custom stream
mode, so nodes push SSE events (route, retrieval, token...) while they work; the wrapper adds meta first and
sources + done last, or a single error event on failure (see docs/dev/API_CONTRACT.md).
"""

from __future__ import annotations

import logging
import operator
import re
import time
from collections.abc import Callable, Iterator
from typing import Annotated, Any, TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from docthread.agents.calculator import CalculatorError, extract_expression, format_number, safe_eval
from docthread.agents.react import ReActAgent
from docthread.agents.sql import SQLRejected
from docthread.agents.web import web_chunks
from docthread.core.contracts import NullBudget, NullCache, NullGuardrails
from docthread.core.errors import DocThreadError, GuardrailBlocked, NotFound, ProviderError, ValidationFailed
from docthread.core.models import Answer, Citation, Principal, ScoredChunk, Timer, Usage, new_id
from docthread.core.text import count_tokens, overlap_ratio, sentences, terms
from docthread.generation.answerer import IDK, GenerationInput
from docthread.memory.conversation import clean
from docthread.observability import metrics as m
from docthread.observability.context import new_request_id, request_id_var
from docthread.providers.llm import price
from docthread.retrieval.grading import CorrectiveRAG
from docthread.retrieval.llmcall import call_json, call_text

log = logging.getLogger(__name__)

ROUTES = ("documents", "sql", "web", "calculator", "chat", "agent")
SQL_TABLES = "customers, outages, bills"
_CACHE_BYPASS = ("route", "prompt", "transform", "top_k", "web", "filters")
_FILTER_KEYS = ("sources", "file_types", "page_min", "page_max")
_TOKEN = re.compile(r"\S+\s*")


def add_usage(a: Usage | None, b: Usage | None) -> Usage:
    return (a or Usage()) + (b or Usage())


class AskState(TypedDict, total=False):
    question: str
    principal: Principal
    session_id: str
    new_session: bool
    options: dict[str, Any]
    streaming: bool
    request_id: str
    started: float
    has_history: bool
    use_cache: bool
    query: str
    history_text: str
    history_turns: list[dict[str, str]]
    route: str
    route_reason: str
    chunks: list[ScoredChunk]
    queries: list[str]
    answer: Answer
    cached: bool
    usage: Annotated[Usage, add_usage]
    trace: Annotated[list[dict[str, Any]], operator.add]


def grounding_score(answer: Answer, chunks: list[ScoredChunk], min_overlap: float = 0.3) -> float:
    """Share of answer sentences whose content terms overlap the cited chunks by at least `min_overlap`."""
    cited = {c.chunk_id for c in answer.citations}
    context = " ".join(sc.chunk.text for sc in chunks if sc.chunk.id in cited)
    sents = [s for s in sentences(clean(answer.answer)) if terms(s)]
    if not sents:
        return 1.0
    if not context:
        return 0.0
    return round(sum(1 for s in sents if overlap_ratio(s, context) >= min_overlap) / len(sents), 3)


def normalise_options(options: Any) -> dict[str, Any]:
    if options is None:
        return {}
    data = options.model_dump(exclude_none=True) if hasattr(options, "model_dump") else dict(options)
    data = {k: v for k, v in data.items() if v is not None}
    if "route" in data and data["route"] not in ROUTES:
        raise ValidationFailed(f"unknown route {data['route']!r}", details={"routes": list(ROUTES)})
    if "prompt" in data and not str(data["prompt"]).startswith("answer@"):
        raise ValidationFailed("options.prompt must be an answer prompt, e.g. answer@v2")
    if "top_k" in data and not 1 <= int(data["top_k"]) <= 50:
        raise ValidationFailed("options.top_k must be between 1 and 50")
    return data


class AskPipeline:
    def __init__(self, c: Any) -> None:
        self.c = c
        self.graph = self._build()

    # ------------------------------------------------------------------ platform ports (with null fallbacks)
    def _port(self, attr: str, null: Any) -> Any:
        try:
            return getattr(self.c, attr)
        except (ImportError, AttributeError) as exc:
            log.debug("%s unavailable (%s); using %s", attr, exc, type(null).__name__)
            return null

    @property
    def guards(self) -> Any:
        return self._port("guards", NullGuardrails())

    @property
    def cache(self) -> Any:
        return self._port("cache", NullCache())

    @property
    def budgets(self) -> Any:
        return self._port("budgets", NullBudget())

    def _setting(self, name: str, default: Any) -> Any:
        return getattr(self.c.settings, name, default)

    # ------------------------------------------------------------------ graph
    def _build(self) -> Any:
        g = StateGraph(AskState)
        steps: dict[str, Callable[[AskState], dict[str, Any]]] = {
            "start": self._start,
            "budget": self._budget,
            "input_guard": self._input_guard,
            "cache_lookup": self._cache_lookup,
            "memory": self._memory,
            "route": self._route,
            "documents": self._documents,
            "sql": self._sql,
            "web": self._web,
            "calculator": self._calculator,
            "chat": self._chat,
            "agent": self._agent,
            "output_check": self._output_check,
            "cache_put": self._cache_put,
            "remember": self._remember,
            "record": self._record,
        }
        for name, fn in steps.items():
            g.add_node(name, self._timed(name, fn))  # type: ignore[call-overload]
        g.add_edge(START, "start")
        g.add_edge("start", "budget")
        g.add_edge("budget", "input_guard")
        g.add_edge("input_guard", "cache_lookup")
        g.add_conditional_edges(
            "cache_lookup", lambda s: "remember" if s.get("cached") else "memory", ["remember", "memory"]
        )
        g.add_edge("memory", "route")
        g.add_conditional_edges("route", lambda s: s["route"], list(ROUTES))
        for r in ROUTES:
            g.add_edge(r, "output_check")
        g.add_edge("output_check", "cache_put")
        g.add_edge("cache_put", "remember")
        g.add_edge("remember", "record")
        g.add_edge("record", END)
        return g.compile()

    @staticmethod
    def _timed(name: str, fn: Callable[[AskState], dict[str, Any]]) -> Callable[[AskState], dict[str, Any]]:
        def node(state: AskState) -> dict[str, Any]:
            t = Timer()
            update = fn(state) or {}
            info = update.pop("info", {})
            m.STAGE_LATENCY.labels(name).observe(t.ms / 1000)
            return {**update, "trace": [{"step": name, "ms": t.ms, **info}]}

        return node

    @staticmethod
    def _emit(state: AskState, event: str, data: dict[str, Any]) -> None:
        if state.get("streaming"):
            get_stream_writer()({"event": event, "data": data})

    def _emit_tokens(self, state: AskState, text: str) -> None:
        for piece in _TOKEN.findall(text):
            self._emit(state, "token", {"text": piece})

    # ------------------------------------------------------------------ public API
    def _initial(
        self, question: str, principal: Principal, session_id: str | None, options: Any, streaming: bool
    ) -> AskState:
        if not question or not question.strip():
            raise ValidationFailed("question must not be empty")
        return AskState(
            question=question.strip(),
            principal=principal,
            session_id=session_id or new_id("ses"),
            new_session=session_id is None,
            options=normalise_options(options),
            streaming=streaming,
            request_id=request_id_var.get() or new_request_id(),
            started=time.perf_counter(),
            usage=Usage(),
            trace=[],
            chunks=[],
            queries=[],
            cached=False,
        )

    def _final(self, state: dict[str, Any]) -> Answer:
        ans: Answer = state["answer"]
        return ans.model_copy(
            update={
                "request_id": state["request_id"],
                "session_id": state["session_id"],
                "route": state.get("route", ans.route),
                "cached": bool(state.get("cached")),
                "usage": state.get("usage") or Usage(),
                "trace": state["trace"],
                "latency_ms": round((time.perf_counter() - state["started"]) * 1000, 2),
            }
        )

    def ask(
        self, question: str, principal: Principal, session_id: str | None = None, options: Any = None
    ) -> Answer:
        state = self._initial(question, principal, session_id, options, streaming=False)
        token = request_id_var.set(state["request_id"])  # logs inside the graph carry this request id
        try:
            final = self.graph.invoke(state)
        except GuardrailBlocked:
            m.ANSWERS.labels("none", "blocked").inc()
            raise
        except ProviderError:
            log.exception("all models failed; answering in degraded mode")
            m.ANSWERS.labels("none", "degraded").inc()
            from docthread.performance.degrade import degraded_answer

            ans = degraded_answer(self.c, question, principal)
            return ans.model_copy(
                update={"request_id": state["request_id"], "session_id": state["session_id"]}
            )
        finally:
            request_id_var.reset(token)
        return self._final(final)

    def stream(
        self, question: str, principal: Principal, session_id: str | None = None, options: Any = None
    ) -> Iterator[dict[str, Any]]:
        try:
            state = self._initial(question, principal, session_id, options, streaming=True)
        except DocThreadError as exc:
            yield {"event": "error", "data": {"code": exc.code, "message": exc.message}}
            return
        yield {
            "event": "meta",
            "data": {"request_id": state["request_id"], "session_id": state["session_id"]},
        }
        final: dict[str, Any] | None = None
        try:
            for mode, chunk in self.graph.stream(state, stream_mode=["custom", "values"]):
                if mode == "custom":
                    yield chunk
                else:
                    final = chunk
            answer = self._final(final or {})
        except ProviderError:
            log.exception("all models failed during stream; answering in degraded mode")
            m.ANSWERS.labels("none", "degraded").inc()
            from docthread.performance.degrade import degraded_answer

            answer = degraded_answer(self.c, question, principal).model_copy(
                update={"request_id": state["request_id"], "session_id": state["session_id"]}
            )
            yield {"event": "token", "data": {"text": answer.answer}}
        except DocThreadError as exc:
            if isinstance(exc, GuardrailBlocked):
                m.ANSWERS.labels("none", "blocked").inc()
            yield {
                "event": "error",
                "data": {"code": exc.code, "message": exc.message, "details": exc.details},
            }
            return
        except Exception:  # noqa: BLE001 - never leak internals into the stream
            log.exception("stream failed")
            yield {"event": "error", "data": {"code": "internal_error", "message": "internal error"}}
            return
        yield {"event": "sources", "data": {"citations": [c.model_dump() for c in answer.citations]}}
        yield {"event": "done", "data": answer.model_dump()}

    # ------------------------------------------------------------------ steps before routing
    def _start(self, s: AskState) -> dict[str, Any]:
        has_history = False
        if not s["new_session"]:
            has_history = self.c.sessions.get(s["session_id"], s["principal"])["message_count"] > 0
        return {
            "has_history": has_history,
            "info": {"session": s["session_id"], "new_session": s["new_session"]},
        }

    def _budget(self, s: AskState) -> dict[str, Any]:
        self.budgets.check(s["principal"])
        return {}

    def _input_guard(self, s: AskState) -> dict[str, Any]:
        r = self.guards.check_input(s["question"], s["principal"])
        if not r.allowed:
            raise GuardrailBlocked(
                "Your message was blocked by a guardrail.",
                details={"reasons": list(r.reasons), "categories": list(r.categories)},
            )
        return {"question": r.text or s["question"], "info": {"categories": list(r.categories)}}

    def _cache_lookup(self, s: AskState) -> dict[str, Any]:
        opts = s["options"]
        use = not s.get("has_history") and not any(k in opts for k in _CACHE_BYPASS)
        hit = self.cache.get(s["question"], s["principal"]) if use else None
        if use:  # skipped lookups are not counted, so the hit-rate panel stays honest
            m.CACHE.labels("hit" if hit else "miss").inc()
        if hit is None:
            return {"use_cache": use, "info": {"result": "miss" if use else "skip"}}
        self._emit(s, "route", {"route": hit.route, "reason": "answer cache hit"})
        self._emit(s, "retrieval", {"count": len(hit.citations), "queries": [], "cached": True})
        self._emit_tokens(s, hit.answer)
        return {
            "use_cache": use,
            "cached": True,
            "route": hit.route,
            "answer": hit.model_copy(update={"cached": True}),
            "info": {"result": "hit"},
        }

    def _memory(self, s: AskState) -> dict[str, Any]:
        mc = self.c.memory.load(None if s["new_session"] else s["session_id"], s["principal"])
        query, usage = self.c.memory.standalone(s["question"], mc.turns)
        return {
            "query": query,
            "history_text": mc.text,
            "history_turns": mc.turns,
            "usage": (mc.usage or Usage()) + usage,
            "info": {"turns": len(mc.turns), "summarised": bool(mc.summary), "query": query},
        }

    def _web_allowed(self, s: AskState) -> bool:
        return bool(self._setting("web_search_enabled", False) or s["options"].get("web"))

    def _route(self, s: AskState) -> dict[str, Any]:
        forced = s["options"].get("route")
        usage = Usage()
        if forced:
            route, reason = forced, "requested in options.route"
        elif not self._setting("router_enabled", True):
            route, reason = "documents", "routing is off"
        else:
            data, usage = call_json(self.c, "route@v1", "route", {"question": s["query"]}, tables=SQL_TABLES)
            route = str((data or {}).get("route") or "documents")
            reason = str((data or {}).get("reason") or "default route")
            if route not in ROUTES or route == "agent":
                route, reason = "documents", f"{reason} (defaulted to documents)"
        if route == "web" and not self._web_allowed(s):
            route, reason = "documents", f"{reason}; web search is off, using documents"
        self._emit(s, "route", {"route": route, "reason": reason})
        return {
            "route": route,
            "route_reason": reason,
            "usage": usage,
            "info": {"route": route, "reason": reason},
        }

    # ------------------------------------------------------------ generation shared by documents and web
    def _generate(self, s: AskState, chunks: list[ScoredChunk]) -> tuple[Answer, Usage]:
        gi = GenerationInput(
            question=s["query"],
            chunks=chunks,
            history=s.get("history_text", ""),
            prompt_ref=s["options"].get("prompt") or self._setting("answer_prompt", "answer@v2"),
            token_budget=int(self._setting("context_token_budget", 3000)),
        )
        if not s.get("streaming"):
            ans = self.c.answerer.generate(gi)
            return ans, ans.usage
        text, cites, refused = "", [], True
        for ev in self.c.answerer.stream(gi):
            if ev.type == "token":
                self._emit(s, "token", {"text": ev.data})
                text += ev.data
            elif ev.type == "sources":
                cites = [Citation(**d) for d in ev.data or []]
                refused = bool(ev.extra.get("refused"))
                text = ev.extra.get("text", text)
        model = getattr(self.c.llm, "last_model", "") or getattr(self.c.llm, "name", "")
        p = sum(count_tokens(sc.chunk.text) for sc in chunks) + count_tokens(s["query"])
        usage = Usage(
            prompt_tokens=p,
            completion_tokens=count_tokens(text),
            cost_usd=price(model, p, count_tokens(text)),
            model=model,
        )
        top = max((sc.score for sc in chunks), default=0.0)
        ans = Answer(
            answer=IDK if refused else text.strip(),
            citations=[] if refused else cites,
            refused=refused,
            confidence=0.0 if refused else round(min(1.0, 0.4 + 0.6 * min(1.0, top)), 2),
        )
        return ans, usage

    def _filter(self, s: AskState) -> Any:
        f = s["options"].get("filters") or {}
        return self.c.search_filter(s["principal"], **{k: f[k] for k in _FILTER_KEYS if f.get(k) is not None})

    # ------------------------------------------------------------------ routes
    def _documents(self, s: AskState) -> dict[str, Any]:
        opts = s["options"]
        crag = CorrectiveRAG(self.c).run(
            s["query"],
            self._filter(s),
            k=opts.get("top_k"),
            transform=opts.get("transform"),
            history=s.get("history_turns"),
            allow_web=self._web_allowed(s),
            grade=bool(self._setting("crag_enabled", True)),
        )
        chunks = self.guards.screen_retrieved(crag.chunks)
        self._emit(s, "retrieval", {"count": len(chunks), "queries": crag.queries})
        ans, usage = self._generate(s, chunks)
        m.RETRIEVED.observe(len(chunks))
        return {
            "answer": ans.model_copy(update={"route": "documents"}),
            "chunks": chunks,
            "queries": crag.queries,
            "route": "documents",
            "usage": crag.usage + usage,
            "info": {"crag": crag.action, "chunks": len(chunks), "retrieval": crag.trace},
        }

    def _tool_answer(
        self,
        s: AskState,
        route: str,
        ans: Answer,
        chunks: list[ScoredChunk],
        queries: list[str],
        usage: Usage,
        info: dict[str, Any],
    ) -> dict[str, Any]:
        self._emit(s, "retrieval", {"count": len(chunks), "queries": queries})
        self._emit_tokens(s, ans.answer)
        return {
            "answer": ans.model_copy(update={"route": route}),
            "chunks": chunks,
            "queries": queries,
            "route": route,
            "usage": usage,
            "info": info,
        }

    def _sql(self, s: AskState) -> dict[str, Any]:
        try:
            res = self.c.sql_tool.run(s["query"], s["principal"])
        except NotFound as exc:
            out = self._documents(s)
            out["info"]["sql_fallback"] = exc.message
            return out
        except SQLRejected as exc:
            names = ", ".join(self.c.sql_tool.table_names(s["principal"])) or SQL_TABLES
            ans = Answer(
                answer=f"I couldn't run a safe query for that ({exc.message}). "
                f"I can answer questions about these tables: {names}.",
                refused=True,
                confidence=0.0,
            )
            return self._tool_answer(s, "sql", ans, [], [], Usage(), {"rejected": exc.message})
        ans = Answer(answer=res.answer, citations=res.citations, confidence=0.9)
        return self._tool_answer(
            s,
            "sql",
            ans,
            res.chunks,
            [res.sql],
            res.usage,
            {"sql": res.sql, "rows": len(res.rows), "tables": res.tables},
        )

    def _web(self, s: AskState) -> dict[str, Any]:
        chunks = self.guards.screen_retrieved(web_chunks(self.c, s["query"], s["principal"].tenant_id))
        self._emit(s, "retrieval", {"count": len(chunks), "queries": [s["query"]]})
        ans, usage = self._generate(s, chunks)
        return {
            "answer": ans.model_copy(update={"route": "web"}),
            "chunks": chunks,
            "queries": [s["query"]],
            "route": "web",
            "usage": usage,
            "info": {"results": len(chunks)},
        }

    def _calculator(self, s: AskState) -> dict[str, Any]:
        expr = extract_expression(s["query"])
        if expr is None:
            ans = Answer(
                answer="I couldn't find a calculation in that question.", refused=True, confidence=0.0
            )
            return self._tool_answer(s, "calculator", ans, [], [], Usage(), {"expression": None})
        try:
            ans = Answer(answer=f"{expr} = {format_number(safe_eval(expr))}", confidence=1.0)
        except CalculatorError as exc:
            ans = Answer(answer=f"I couldn't calculate that: {exc.message}.", refused=True, confidence=0.0)
        return self._tool_answer(s, "calculator", ans, [], [expr], Usage(), {"expression": expr})

    def _chat(self, s: AskState) -> dict[str, Any]:
        text, usage = call_text(self.c, "chat@v1", "chat", {"question": s["question"]})
        ans = Answer(answer=(text or "Hello! How can I help with your documents?").strip(), confidence=1.0)
        return self._tool_answer(s, "chat", ans, [], [], usage, {})

    def _agent(self, s: AskState) -> dict[str, Any]:
        res = ReActAgent(self.c).run(s["query"], s["principal"], self._filter(s), s.get("history_text", ""))
        chunks = self.guards.screen_retrieved(res.chunks) if res.chunks else []
        ans = Answer(
            answer=res.answer,
            citations=res.citations,
            refused=res.refused,
            confidence=0.0 if res.refused else 0.7,
        )
        queries = [str(st.get("input", "")) for st in res.steps]
        return self._tool_answer(s, "agent", ans, chunks, queries, res.usage, {"steps": res.steps})

    # ------------------------------------------------------------------ after the answer
    def _output_check(self, s: AskState) -> dict[str, Any]:
        ans, chunks = s["answer"], s.get("chunks") or []
        guards = self.guards
        if isinstance(guards, NullGuardrails):
            if not ans.refused and s.get("route") in ("documents", "web", "agent") and chunks:
                score = grounding_score(ans, chunks)
                ans = ans.model_copy(
                    update={
                        "grounding_score": score,
                        "grounded": score >= float(self._setting("grounding_threshold", 0.35)),
                    }
                )
        else:
            ans = guards.check_output(ans, chunks)
        m.GROUNDING.observe(ans.grounding_score)
        return {"answer": ans, "info": {"grounded": ans.grounded, "grounding_score": ans.grounding_score}}

    def _cache_put(self, s: AskState) -> dict[str, Any]:
        ans = s["answer"]
        if s.get("use_cache") and ans.grounded and not ans.refused:
            self.cache.put(s["question"], s["principal"], ans)
            return {"info": {"stored": True}}
        return {"info": {"stored": False}}

    def _remember(self, s: AskState) -> dict[str, Any]:
        sid, p = s["session_id"], s["principal"]
        if s["new_session"]:
            self.c.sessions.create(p, title=s["question"], session_id=sid)
        ans = s["answer"]
        self.c.sessions.append(sid, p, "user", s["question"], request_id=s["request_id"])
        self.c.sessions.append(
            sid,
            p,
            "assistant",
            ans.answer,
            sources=[c.model_dump() for c in ans.citations],
            request_id=s["request_id"],
        )
        return {"info": {"session_id": sid}}

    def _record(self, s: AskState) -> dict[str, Any]:
        p, usage, ans = s["principal"], s.get("usage") or Usage(), s["answer"]
        self.budgets.record(p, usage)
        m.record_usage(usage, p.tenant_id)
        route = s.get("route") or ans.route
        outcome = (
            "cached"
            if s.get("cached")
            else "refused"
            if ans.refused
            else "grounded"
            if ans.grounded
            else "ungrounded"
        )
        m.ANSWERS.labels(route, outcome).inc()
        m.ASK_LATENCY.labels(route).observe(time.perf_counter() - s["started"])
        return {"info": {"outcome": outcome, "tokens": usage.prompt_tokens + usage.completion_tokens}}
