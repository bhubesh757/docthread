// Demo mode: replays responses recorded from a real DocThread server (mock mode, made-up Brightvale data).
// Only built when VITE_DEMO=1. It replaces window.fetch for /v1 and /healthz, so the real UI runs unchanged
// in a static page with no backend. Writes (uploads, new users, keys) change in-page state only.
import recording from "./recording.json";
import { setToken } from "../lib/tokenStore";

type Json = Record<string, unknown>;
type Ev = { event: string; data: Json };
type Rec = {
  get: Record<string, unknown>;
  chat: { question: string; events: Ev[] }[];
  search: { query: string; json: Json }[];
  token: Json;
  eval_run: Json;
  upload_job: Json;
};

const rec = recording as unknown as Rec;
const state = {
  documents: structuredClone(rec.get["/v1/documents"]) as Json[],
  users: structuredClone(rec.get["/v1/users"]) as Json[],
  groups: structuredClone(rec.get["/v1/groups"]) as Json[],
  keys: structuredClone(rec.get["/v1/api-keys"]) as Json[],
  sessions: structuredClone(rec.get["/v1/sessions"]) as Json[],
  messages: new Map<string, Json[]>(),
  evalRuns: structuredClone(rec.get["/v1/eval/runs"]) as Json[],
};
const now = () => new Date().toISOString();
const rid = (p: string) => `${p}_demo${Math.random().toString(16).slice(2, 14)}`;

function words(s: string): Set<string> {
  return new Set(s.toLowerCase().match(/[a-z0-9-]+/g)?.filter((w) => w.length > 2) ?? []);
}

/** The recorded question closest to what was typed (word overlap), if close enough. */
function matchChat(q: string): Ev[] | null {
  const qw = words(q);
  let best: { score: number; events: Ev[] } | null = null;
  for (const c of rec.chat) {
    if (c.question.toLowerCase() === q.trim().toLowerCase()) return c.events;
    const cw = words(c.question);
    const inter = [...qw].filter((w) => cw.has(w)).length;
    const score = inter / Math.max(1, Math.min(qw.size, cw.size) + Math.abs(qw.size - cw.size) / 2);
    if (!best || score > best.score) best = { score, events: c.events };
  }
  return best && best.score >= 0.5 ? best.events : null;
}

function idkEvents(q: string): Ev[] {
  const text = "I don't know based on the documents I can see.";
  const answer = {
    answer: text, citations: [], confidence: 0, route: "documents", grounded: true, grounding_score: 1,
    cached: false, refused: true, usage: { prompt_tokens: 0, completion_tokens: 0, cost_usd: 0, model: "fake" },
    request_id: "", session_id: null, trace: [], latency_ms: 40, question: q,
  };
  return [
    { event: "meta", data: { request_id: "", session_id: null } },
    { event: "route", data: { route: "documents", reason: "question about internal knowledge" } },
    { event: "retrieval", data: { count: 0, queries: [q] } },
    ...text.split(/(?<= )/).map((t) => ({ event: "token", data: { text: t } })),
    { event: "sources", data: { citations: [] } },
    { event: "done", data: answer },
  ];
}

function json(body: unknown, status = 200): Response {
  return new Response(status === 204 ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", "X-Request-ID": rid("req") },
  });
}

function streamChat(question: string, sessionId: string | null, signal?: AbortSignal | null): Response {
  const base = matchChat(question) ?? idkEvents(question);
  const sid = sessionId ?? rid("ses");
  const reqId = rid("req");
  const enc = new TextEncoder();
  let answerText = "";
  const body = new ReadableStream<Uint8Array>({
    async start(ctrl) {
      for (const ev of base) {
        if (signal?.aborted) break;
        let data: Json = ev.data;
        if (ev.event === "meta") data = { request_id: reqId, session_id: sid };
        if (ev.event === "done") data = { ...ev.data, request_id: reqId, session_id: sid };
        if (ev.event === "token") answerText += String((ev.data as Json).text ?? "");
        ctrl.enqueue(enc.encode(`event: ${ev.event}\ndata: ${JSON.stringify(data)}\n\n`));
        await new Promise((r) => setTimeout(r, ev.event === "token" ? 45 : 220));
      }
      rememberTurn(sid, question, answerText || String((base.at(-1)?.data as Json)?.message ?? ""), reqId);
      ctrl.close();
    },
  });
  return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

function rememberTurn(sid: string, q: string, a: string, reqId: string) {
  if (!state.sessions.some((s) => s.id === sid)) {
    state.sessions.unshift({ id: sid, title: q.slice(0, 60), created_at: now(), updated_at: now(), message_count: 0 });
  }
  const msgs = state.messages.get(sid) ?? [];
  msgs.push({ role: "user", content: q, sources: [], request_id: reqId, created_at: now() });
  msgs.push({ role: "assistant", content: a, sources: [], request_id: reqId, created_at: now() });
  state.messages.set(sid, msgs);
  const s = state.sessions.find((x) => x.id === sid);
  if (s) s.message_count = msgs.length;
}

async function handle(method: string, url: URL, init?: RequestInit): Promise<Response> {
  const path = url.pathname;
  const body = typeof init?.body === "string" ? (JSON.parse(init.body) as Json) : null;

  if (path === "/v1/auth/token") return json(rec.token);
  if (path === "/v1/chat" && method === "POST") {
    const q = String(body?.question ?? "");
    const sid = (body?.session_id as string) ?? null;
    if (body?.stream) return streamChat(q, sid, init?.signal);
    const done = (matchChat(q) ?? idkEvents(q)).find((e) => e.event === "done");
    return done ? json(done.data) : json({ error: { code: "guardrail_blocked", message: "Blocked" } }, 400);
  }
  if (path === "/v1/search") {
    const q = String(body?.query ?? "");
    const hit = rec.search.find((s) => s.query === q) ??
      rec.search.reduce((a, b) => ([...words(q)].filter((w) => words(b.query).has(w)).length >
        [...words(q)].filter((w) => words(a.query).has(w)).length ? b : a));
    return json({ ...hit.json, queries: [q] });
  }
  if (path === "/v1/documents" && method === "POST") {
    const form = init?.body as FormData;
    const file = form?.get("file") as File | null;
    const name = file?.name ?? "upload.md";
    const groups = String(form?.get("groups") ?? "public").split(",");
    state.documents = state.documents.filter((d) => d.source !== name);
    state.documents.push({
      source: name, chunks: Math.max(1, Math.round((file?.size ?? 800) / 1600)), groups,
      file_type: name.split(".").pop(), content_hash: rid("sha"), ingested_at: now(),
    });
    return json({ ...rec.upload_job, job_id: rid("job"), source: name, status: "queued" }, 202);
  }
  if (path.startsWith("/v1/jobs/")) {
    return json({ id: path.split("/").pop(), kind: "ingest", status: "succeeded", attempts: 1,
      result: { chunks: 3, skipped: false }, error: null, created_at: now(), updated_at: now() });
  }
  if (path.startsWith("/v1/documents/") && method === "DELETE") {
    const src = decodeURIComponent(path.slice("/v1/documents/".length));
    state.documents = state.documents.filter((d) => d.source !== src);
    return json(null, 204);
  }
  if (path === "/v1/documents/reindex") return json({ job_id: rid("job"), status: "queued" }, 202);
  if (path === "/v1/documents" && method === "GET") return json(state.documents);
  if (path === "/v1/sessions" && method === "GET") return json(state.sessions);
  if (path === "/v1/sessions" && method === "POST") {
    const s = { id: rid("ses"), title: String(body?.title ?? "New chat"), created_at: now(), updated_at: now(), message_count: 0 };
    state.sessions.unshift(s);
    return json(s, 201);
  }
  if (path.startsWith("/v1/sessions/")) {
    const id = decodeURIComponent(path.slice("/v1/sessions/".length));
    if (method === "DELETE") {
      state.sessions = state.sessions.filter((s) => s.id !== id);
      return json(null, 204);
    }
    const recorded = rec.get[path] as Json | undefined;
    const s = state.sessions.find((x) => x.id === id) ?? { id, title: "Chat" };
    return json(recorded ?? { ...s, messages: state.messages.get(id) ?? [] });
  }
  if (path === "/v1/users" && method === "POST") {
    const u = { id: rid("usr"), ...body, disabled: false, created_at: now() };
    state.users.push(u);
    return json(u, 201);
  }
  if (path.startsWith("/v1/users/")) {
    const id = decodeURIComponent(path.split("/").pop() ?? "");
    if (method === "DELETE") {
      state.users = state.users.filter((u) => u.id !== id);
      return json(null, 204);
    }
    const u = state.users.find((x) => x.id === id);
    if (u) Object.assign(u, body);
    return json(u ?? {});
  }
  if (path === "/v1/users") return json(state.users);
  if (path === "/v1/groups" && method === "POST") {
    const g = { id: rid("grp"), ...body, created_at: now() };
    state.groups.push(g);
    return json(g, 201);
  }
  if (path === "/v1/groups") return json(state.groups);
  if (path === "/v1/api-keys" && method === "POST") {
    const k = { id: rid("key"), name: body?.name, role: body?.role ?? "member", groups: body?.groups ?? ["public"],
      prefix: "sk_live_demo", created_at: now(), expires_at: null, last_used_at: null, revoked: false };
    state.keys.push(k);
    return json({ ...k, key: "sk_live_demo_not_a_real_key_shown_once" }, 201);
  }
  if (path.startsWith("/v1/api-keys/") && method === "DELETE") {
    const id = decodeURIComponent(path.split("/").pop() ?? "");
    state.keys = state.keys.filter((k) => k.id !== id);
    return json(null, 204);
  }
  if (path === "/v1/api-keys") return json(state.keys);
  if (path === "/v1/eval/run") {
    const r = { ...rec.eval_run, run_id: rid("run"), created_at: now() };
    state.evalRuns.unshift(r);
    await new Promise((res) => setTimeout(res, 1200));
    return json(r);
  }
  if (path === "/v1/eval/runs") return json(state.evalRuns);
  if (path === "/v1/feedback") return json({ ok: true }, 201);
  const recorded = rec.get[path + url.search] ?? rec.get[path];
  if (recorded !== undefined) return json(recorded);
  return json({ error: { code: "not_found", message: `Not in the demo recording: ${path}` } }, 404);
}

export function installDemo(): void {
  const real = window.fetch.bind(window);
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const raw = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    const url = new URL(raw, "https://demo.docthread.local");
    if (url.pathname.startsWith("/v1") || url.pathname === "/healthz" || url.pathname === "/readyz") {
      return handle((init?.method ?? "GET").toUpperCase(), url, init);
    }
    return real(input, init);
  };
  setToken("demo.jwt.token");
  const bar = document.createElement("div");
  bar.setAttribute("role", "note");
  bar.style.cssText =
    "position:fixed;left:50%;bottom:12px;transform:translateX(-50%);z-index:9999;max-width:min(92vw,720px);" +
    "background:#111827;color:#f9fafb;font:13px/1.45 Inter,system-ui,sans-serif;padding:8px 14px;border-radius:10px;" +
    "box-shadow:0 6px 24px rgba(0,0,0,.25);text-align:center";
  bar.textContent =
    "Demo: the real DocThread web app replaying answers recorded from a real server run in mock mode, on made-up " +
    "Brightvale Energy data. Try the suggested questions; other questions get \"I don't know\". Nothing leaves this page.";
  document.addEventListener("DOMContentLoaded", () => document.body.appendChild(bar));
  if (document.readyState !== "loading") document.body.appendChild(bar);
}
