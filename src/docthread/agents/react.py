"""ReAct agent (course branch 09): Reason -> Act (call a tool) -> Observe, up to 5 steps, then answer.

All tools are read-only: search_documents, list_documents, run_sql, calculator. The model replies with a JSON
action each step. Under FakeLLM (mock mode) the agent takes a deterministic path: it picks the tool with
the same rules as the router, observes once and answers, so tests and demos are repeatable.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from docthread.core.errors import DocThreadError, ProviderError
from docthread.core.models import Citation, Principal, ScoredChunk, SearchFilter, Usage
from docthread.generation.answerer import IDK, GenerationInput, citations_from, is_idk, strip_invalid_markers
from docthread.providers.llm import parse_json
from docthread.retrieval.llmcall import call_json

MAX_STEPS = 5
OBS_CHARS = 1500


@dataclass
class Observation:
    text: str
    chunks: list[ScoredChunk] = field(default_factory=list)
    citations: list[Citation] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)


@dataclass
class AgentResult:
    answer: str
    citations: list[Citation]
    chunks: list[ScoredChunk]
    steps: list[dict[str, Any]]
    usage: Usage
    refused: bool = False


@dataclass
class Tool:
    name: str
    description: str
    fn: Callable[[str], Observation]


class ReActAgent:
    def __init__(self, c: Any, max_steps: int = MAX_STEPS) -> None:
        self.c = c
        self.max_steps = max_steps

    # ------------------------------------------------------------------ tools
    def tools(self, principal: Principal, flt: SearchFilter) -> dict[str, Tool]:
        def search_documents(q: str) -> Observation:
            r = self.c.retriever.retrieve(q, flt)
            text = "\n".join(
                f"[{sc.chunk.id}] ({sc.chunk.citation_label}) {sc.chunk.text[:300]}" for sc in r.chunks
            )
            return Observation(text or "No matching documents.", r.chunks, usage=r.usage)

        def list_documents(_: str) -> Observation:
            groups = None if "*" in flt.groups else flt.groups
            rows = self.c.store.list_sources(flt.tenant_id, groups)
            return Observation(
                "\n".join(f"{r['source']} ({r['chunks']} chunks)" for r in rows) or "No documents."
            )

        def run_sql(q: str) -> Observation:
            tool = self.c.sql_tool
            res = (
                tool.execute(q, principal)
                if q.strip().lower().startswith(("select", "with"))
                else tool.run(q, principal)
            )
            return Observation(
                f"[{res.chunks[0].chunk.id}] {res.answer}", res.chunks, res.citations, res.usage
            )

        def calculator(expr: str) -> Observation:
            from docthread.agents.calculator import extract_expression, format_number, safe_eval

            e = extract_expression(expr) or expr
            return Observation(f"{e} = {format_number(safe_eval(e))}")

        return {
            t.name: t
            for t in [
                Tool(
                    "search_documents",
                    "Search the organisation's documents. Input: a search query.",
                    search_documents,
                ),
                Tool(
                    "list_documents", "List the document sources you can see. Input: empty.", list_documents
                ),
                Tool(
                    "run_sql", "Answer counts/totals from tables. Input: a question or one SELECT.", run_sql
                ),
                Tool("calculator", "Exact arithmetic. Input: an expression like (2+3)*4.", calculator),
            ]
        }

    @staticmethod
    def _call(tool: Tool, arg: str) -> Observation:
        try:
            return tool.fn(arg)
        except DocThreadError as exc:  # tool errors become observations so the agent can recover
            return Observation(f"error: {exc.message}")

    # ------------------------------------------------------------------ run
    def run(self, question: str, principal: Principal, flt: SearchFilter, history: str = "") -> AgentResult:
        tools = self.tools(principal, flt)
        if getattr(self.c.llm, "name", "") == "fake":
            return self._deterministic(question, tools, history)
        return self._loop(question, tools, history)

    def _deterministic(self, question: str, tools: dict[str, Tool], history: str) -> AgentResult:
        route, usage = call_json(
            self.c, "route@v1", "route", {"question": question}, tables="customers, outages, bills"
        )
        name = {"calculator": "calculator", "sql": "run_sql"}.get(
            str((route or {}).get("route")), "search_documents"
        )
        if "list" in question.lower() and "document" in question.lower():
            name = "list_documents"
        obs = self._call(tools[name], question)
        steps = [
            {
                "step": 1,
                "thought": f"use {name} (router rules)",
                "action": name,
                "input": question,
                "observation": obs.text[:OBS_CHARS],
            }
        ]
        return self._finish(question, [obs], steps, usage + obs.usage, history, final=None)

    def _loop(self, question: str, tools: dict[str, Tool], history: str) -> AgentResult:
        desc = "\n".join(f"- {t.name}: {t.description}" for t in tools.values())
        steps: list[dict[str, Any]] = []
        observations: list[Observation] = []
        usage = Usage()
        final: dict[str, Any] | None = None
        for i in range(1, self.max_steps + 2):  # max_steps tool calls + one final turn
            pad = "\n".join(json.dumps(s) for s in steps) or "(none yet)"
            msgs = self.c.prompts.get("react@v1").render(
                tools=desc, question=question, scratchpad=pad, max_steps=self.max_steps
            )
            try:
                res = self.c.llm.complete(msgs, task="react", meta={"question": question}, json_mode=True)
                usage = usage + res.usage
                data = parse_json(res.text)
            except ProviderError:
                break
            if "final_answer" in data or i > self.max_steps:
                final = data if "final_answer" in data else None
                break
            name, arg = str(data.get("action", "")), str(data.get("input", ""))
            tool = tools.get(name)
            obs = self._call(tool, arg) if tool else Observation(f"error: unknown tool {name}")
            observations.append(obs)
            usage = usage + obs.usage
            steps.append(
                {
                    "step": i,
                    "thought": str(data.get("thought", ""))[:300],
                    "action": name,
                    "input": arg,
                    "observation": obs.text[:OBS_CHARS],
                }
            )
        return self._finish(question, observations, steps, usage, history, final)

    def _finish(
        self,
        question: str,
        observations: list[Observation],
        steps: list[dict[str, Any]],
        usage: Usage,
        history: str,
        final: dict[str, Any] | None,
    ) -> AgentResult:
        chunks = list({sc.chunk.id: sc for o in observations for sc in o.chunks}.values())
        tool_cites = [c for o in observations for c in o.citations]
        if final is not None:
            text = str(final.get("final_answer", "")).strip()
            cites, invalid = citations_from([str(x) for x in final.get("citations", [])], text, chunks)
            text = strip_invalid_markers(text, invalid)
        elif tool_cites or (observations and not observations[-1].chunks):
            text, cites = observations[-1].text if observations else IDK, tool_cites
            text = text.split("] ", 1)[1] if text.startswith("[t_") else text
        else:
            ans = self.c.answerer.generate(
                GenerationInput(
                    question=question,
                    chunks=chunks,
                    history=history,
                    prompt_ref=getattr(self.c.settings, "answer_prompt", "answer@v2"),
                )
            )
            text, cites, usage = ans.answer, ans.citations, usage + ans.usage
        refused = is_idk(text) or text.startswith("error:")
        return AgentResult(IDK if refused else text, [] if refused else cites, chunks, steps, usage, refused)
