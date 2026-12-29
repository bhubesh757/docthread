// Typed client for the DocThread REST API (docs/dev/API_CONTRACT.md).
// Every non-2xx response becomes an ApiError carrying the server's stable error code and request id.

import { getApiBase } from "./settings";
import { parseData, readSSE } from "./sse";
import { getToken } from "./tokenStore";
import type {
  Answer,
  ApiKey,
  AuditEntry,
  ChatRequest,
  CreatedApiKey,
  DocumentInfo,
  EvalReport,
  Group,
  Info,
  IngestResult,
  Job,
  Me,
  SearchRequest,
  SearchResponse,
  Session,
  SessionDetail,
  Stats,
  StreamEvent,
  Tenant,
  Token,
  UploadAccepted,
  User,
} from "./types";

export interface LlmSettings {
  source: "saved" | "environment";
  provider: string;
  model: string;
  base_url: string;
  key_hint: string;
  providers: { id: string; label: string; default_model: string }[];
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown>;
  readonly requestId?: string;
  readonly retryAfter?: number;

  constructor(opts: {
    status: number;
    code: string;
    message: string;
    details?: Record<string, unknown>;
    requestId?: string;
    retryAfter?: number;
  }) {
    super(opts.message);
    this.name = "ApiError";
    this.status = opts.status;
    this.code = opts.code;
    this.details = opts.details ?? {};
    this.requestId = opts.requestId;
    this.retryAfter = opts.retryAfter;
  }

  get isAuth(): boolean {
    return this.status === 401;
  }
}

/** Build an ApiError from a failed Response (JSON error body, FastAPI detail, or plain text). */
export async function toApiError(res: Response): Promise<ApiError> {
  const text = await res.text().catch(() => "");
  let body: unknown = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    body = null;
  }
  const err = (body as { error?: Record<string, unknown> } | null)?.error;
  const detail = (body as { detail?: unknown } | null)?.detail;
  const retry = res.headers.get("retry-after");
  return new ApiError({
    status: res.status,
    code: (err?.code as string) ?? (res.status >= 500 ? "server_error" : "error"),
    message:
      (err?.message as string) ??
      (typeof detail === "string" ? detail : undefined) ??
      (text && text.length < 300 ? text : res.statusText || `HTTP ${res.status}`),
    details: (err?.details as Record<string, unknown>) ?? {},
    requestId: (err?.request_id as string) ?? res.headers.get("x-request-id") ?? undefined,
    retryAfter: retry && !Number.isNaN(Number(retry)) ? Number(retry) : undefined,
  });
}

export interface ClientOptions {
  baseUrl?: () => string;
  token?: () => string | null;
  fetch?: typeof fetch;
  onUnauthorized?: () => void;
}

type Query = Record<string, string | number | boolean | undefined | null>;

export class DocThreadApi {
  private readonly base: () => string;
  private readonly token: () => string | null;
  private readonly fetchImpl: typeof fetch;
  onUnauthorized?: () => void;

  constructor(opts: ClientOptions = {}) {
    this.base = opts.baseUrl ?? getApiBase;
    this.token = opts.token ?? getToken;
    this.fetchImpl = opts.fetch ?? ((...args) => fetch(...args));
    this.onUnauthorized = opts.onUnauthorized;
  }

  url(path: string, query?: Query): string {
    const qs = query
      ? Object.entries(query)
          .filter(([, v]) => v !== undefined && v !== null && v !== "")
          .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`)
          .join("&")
      : "";
    return `${this.base()}${path}${qs ? `?${qs}` : ""}`;
  }

  private headers(extra?: HeadersInit, auth = true): Headers {
    const h = new Headers(extra);
    if (!h.has("Accept")) h.set("Accept", "application/json");
    const token = auth ? this.token() : null;
    if (token) h.set("Authorization", `Bearer ${token}`);
    return h;
  }

  /** Low-level request: returns the Response or throws ApiError (status 0 = network failure). */
  async raw(path: string, init: RequestInit & { query?: Query; auth?: boolean } = {}): Promise<Response> {
    const { query, auth = true, ...rest } = init;
    let res: Response;
    try {
      res = await this.fetchImpl(this.url(path, query), { ...rest, headers: this.headers(rest.headers, auth) });
    } catch (e) {
      if ((e as Error)?.name === "AbortError") throw e;
      throw new ApiError({
        status: 0,
        code: "network_error",
        message: `Cannot reach the DocThread API at ${this.base() || window.location.origin}. Is the server running?`,
      });
    }
    if (!res.ok) {
      const err = await toApiError(res);
      if (err.status === 401 && auth) this.onUnauthorized?.();
      throw err;
    }
    return res;
  }

  async request<T>(path: string, init: RequestInit & { query?: Query; auth?: boolean; json?: unknown } = {}): Promise<T> {
    const { json, ...rest } = init;
    const opts: RequestInit & { query?: Query; auth?: boolean } = { ...rest };
    if (json !== undefined) {
      opts.body = JSON.stringify(json);
      opts.headers = { "Content-Type": "application/json", ...(rest.headers as Record<string, string>) };
    }
    const res = await this.raw(path, opts);
    if (res.status === 204) return undefined as T;
    const text = await res.text();
    return (text ? JSON.parse(text) : undefined) as T;
  }

  // --- public / auth -----------------------------------------------------------------------------
  info = () => this.request<Info>("/v1/info", { auth: false });
  health = () => this.request<{ status: string }>("/healthz", { auth: false });
  exchangeKey = (apiKey: string) =>
    this.request<Token>("/v1/auth/token", { method: "POST", json: { api_key: apiKey }, auth: false });
  me = () => this.request<Me>("/v1/auth/me");

  // --- answering model (server owner) ------------------------------------------------------------
  llmSettings = () => this.request<LlmSettings>("/v1/admin/llm");
  saveLlm = (body: { provider: string; api_key: string; model?: string; base_url?: string }) =>
    this.request<LlmSettings>("/v1/admin/llm", { method: "POST", json: body });
  clearLlm = () => this.request<LlmSettings>("/v1/admin/llm", { method: "DELETE" });

  // --- chat --------------------------------------------------------------------------------------
  chat = (body: ChatRequest) => this.request<Answer>("/v1/chat", { method: "POST", json: { ...body, stream: false } });

  /**
   * Stream an answer. `onEvent` receives each typed event in order; resolves with the final Answer
   * (from the `done` event) or null if the stream ended early. Abort with `signal` (the Stop button).
   */
  async chatStream(
    body: ChatRequest,
    onEvent: (ev: StreamEvent) => void,
    signal?: AbortSignal,
  ): Promise<Answer | null> {
    const res = await this.raw("/v1/chat", {
      method: "POST",
      body: JSON.stringify({ ...body, stream: true }),
      headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
      signal,
    });
    if (!res.body) throw new ApiError({ status: res.status, code: "no_body", message: "Empty stream" });
    let final: Answer | null = null;
    for await (const raw of readSSE(res.body)) {
      const data = parseData(raw);
      const ev = (raw.event === "token" && typeof data === "string"
        ? { event: "token", data: { text: data } }
        : { event: raw.event, data }) as StreamEvent;
      if (ev.event === "done") final = ev.data;
      onEvent(ev);
    }
    return final;
  }

  search = (body: SearchRequest) => this.request<SearchResponse>("/v1/search", { method: "POST", json: body });

  // --- documents & jobs --------------------------------------------------------------------------
  listDocuments = () => this.request<DocumentInfo[]>("/v1/documents");
  staleDocuments = () => this.request<DocumentInfo[]>("/v1/documents/stale");
  deleteDocument = (source: string) =>
    this.request<void>(`/v1/documents/${encodeURIComponent(source)}`, { method: "DELETE" });
  reindex = (sources?: string[]) =>
    this.request<Job | UploadAccepted>("/v1/documents/reindex", { method: "POST", json: sources ? { sources } : {} });
  uploadDocument = (file: File, groups: string[], metadata?: Record<string, unknown>) => {
    const form = new FormData();
    form.append("file", file, file.name);
    if (groups.length) form.append("groups", groups.join(","));
    if (metadata) form.append("metadata", JSON.stringify(metadata));
    return this.request<UploadAccepted | IngestResult>("/v1/documents", { method: "POST", body: form });
  };
  getJob = (id: string) => this.request<Job>(`/v1/jobs/${encodeURIComponent(id)}`);
  listJobs = () => this.request<Job[]>("/v1/jobs");

  // --- sessions & feedback -----------------------------------------------------------------------
  listSessions = () => this.request<Session[]>("/v1/sessions");
  createSession = (title?: string) => this.request<Session>("/v1/sessions", { method: "POST", json: title ? { title } : {} });
  getSession = (id: string) => this.request<SessionDetail>(`/v1/sessions/${encodeURIComponent(id)}`);
  deleteSession = (id: string) => this.request<void>(`/v1/sessions/${encodeURIComponent(id)}`, { method: "DELETE" });
  feedback = (request_id: string, rating: "up" | "down", comment?: string) =>
    this.request<unknown>("/v1/feedback", { method: "POST", json: { request_id, rating, comment } });

  // --- admin -------------------------------------------------------------------------------------
  currentTenant = () => this.request<Tenant>("/v1/tenants/current");
  stats = () => this.request<Stats>("/v1/admin/stats");
  audit = async () => {
    const data = await this.request<AuditEntry[] | { items: AuditEntry[] }>("/v1/admin/audit");
    return Array.isArray(data) ? data : (data?.items ?? []);
  };
  listUsers = () => this.request<User[]>("/v1/users");
  createUser = (body: { email: string; role: string; groups: string[] }) =>
    this.request<User>("/v1/users", { method: "POST", json: body });
  updateUser = (id: string, body: Partial<Pick<User, "role" | "groups" | "disabled">>) =>
    this.request<User>(`/v1/users/${encodeURIComponent(id)}`, { method: "PATCH", json: body });
  deleteUser = (id: string) => this.request<void>(`/v1/users/${encodeURIComponent(id)}`, { method: "DELETE" });
  listGroups = () => this.request<Group[]>("/v1/groups");
  createGroup = (body: { name: string; description: string }) =>
    this.request<Group>("/v1/groups", { method: "POST", json: body });
  listApiKeys = () => this.request<ApiKey[]>("/v1/api-keys");
  createApiKey = (body: { name: string; role?: string; groups?: string[]; expires_in_days?: number }) =>
    this.request<CreatedApiKey>("/v1/api-keys", { method: "POST", json: body });
  revokeApiKey = (id: string) => this.request<void>(`/v1/api-keys/${encodeURIComponent(id)}`, { method: "DELETE" });

  // --- evaluation --------------------------------------------------------------------------------
  runEval = async (dataset = "golden") =>
    normalizeEval(await this.request<EvalReport>("/v1/eval/run", { method: "POST", json: { dataset } }));
  evalRuns = async () => ((await this.request<EvalReport[]>("/v1/eval/runs")) ?? []).map(normalizeEval);
}

/** The server reports `{run_id, summary}`; expose numeric summary values as `metrics` and `run_id` as `id`. */
export function normalizeEval(r: EvalReport): EvalReport {
  const metrics: Record<string, number> = { ...(r.metrics ?? {}) };
  if (!Object.keys(metrics).length && r.summary) {
    for (const [k, v] of Object.entries(r.summary)) if (typeof v === "number") metrics[k] = v;
  }
  return { ...r, id: r.id ?? r.run_id, metrics };
}

/** True when the /v1/info feature list (array or flag map) enables `name`. */
export function hasFeature(info: Info | undefined, name: string): boolean {
  const f = info?.features;
  if (!f) return false;
  return Array.isArray(f) ? f.includes(name) : Boolean(f[name]);
}

/** Where "Sign in with SSO" should send the browser, if the server advertises one. */
export function ssoUrl(info: Info | undefined): string | null {
  if (!hasFeature(info, "oidc")) return null;
  return info?.oidc?.login_url ?? info?.oidc?.authorize_url ?? info?.oidc_login_url ?? info?.sso_url ?? null;
}

/** True when an upload answer is an async job (202) rather than an inline IngestResult (201). */
export const isAccepted = (r: UploadAccepted | IngestResult): r is UploadAccepted =>
  typeof (r as UploadAccepted).job_id === "string";

export const api = new DocThreadApi();
