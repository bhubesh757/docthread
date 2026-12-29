// Types mirroring docs/dev/API_CONTRACT.md. Optional fields keep the UI tolerant of older/newer servers.

export type Role = "owner" | "admin" | "member" | "viewer" | "service";

export interface ApiErrorBody {
  error: { code: string; message: string; details?: Record<string, unknown>; request_id?: string };
}

export interface Token {
  access_token: string;
  token_type: string;
  expires_in: number;
}

export interface Me {
  user_id: string;
  tenant_id: string;
  role: Role;
  groups: string[];
  auth_method: string;
  permissions: string[];
}

export interface Info {
  name: string;
  version: string;
  mode: string;
  llm?: unknown;
  embedder?: unknown;
  vector_store?: unknown;
  features?: string[] | Record<string, unknown>;
  oidc?: { login_url?: string; authorize_url?: string; issuer?: string } | null;
  oidc_login_url?: string;
  sso_url?: string;
  grafana_url?: string;
}

export interface Citation {
  chunk_id: string;
  source: string;
  label: string;
  quote: string;
  score: number;
}

export interface Usage {
  prompt_tokens: number;
  completion_tokens: number;
  cost_usd: number;
  model: string;
}

export interface Answer {
  answer: string;
  citations: Citation[];
  confidence: number;
  route: string;
  grounded: boolean;
  grounding_score: number;
  cached: boolean;
  refused: boolean;
  usage: Usage;
  request_id: string;
  session_id: string | null;
  trace: Record<string, unknown>[];
  latency_ms: number;
  suggestions?: string[];
}

export interface ChatOptions {
  top_k?: number;
  route?: string;
  prompt?: string;
  transform?: string;
  web?: boolean;
}

export interface ChatRequest {
  question: string;
  session_id?: string | null;
  stream?: boolean;
  options?: ChatOptions;
}

/** Typed SSE events of POST /v1/chat with stream=true. */
export type StreamEvent =
  | { event: "meta"; data: { request_id: string; session_id: string | null } }
  | { event: "route"; data: { route: string; reason: string } }
  | { event: "retrieval"; data: { count: number; queries: string[] } }
  | { event: "token"; data: { text: string } }
  | { event: "sources"; data: { citations: Citation[] } }
  | { event: "done"; data: Answer }
  | { event: "error"; data: { code: string; message: string } };

export interface SearchFilters {
  sources?: string[];
  file_types?: string[];
  page_min?: number;
  page_max?: number;
}

export interface SearchRequest {
  query: string;
  top_k?: number;
  transform?: string;
  filters?: SearchFilters;
}

export interface SearchHit {
  chunk_id: string;
  source: string;
  label: string;
  text: string;
  score: number;
  retriever: string;
  metadata: Record<string, unknown>;
}

export interface SearchResponse {
  results: SearchHit[];
  queries: string[];
  latency_ms: number;
}

export interface DocumentInfo {
  source: string;
  chunks: number;
  groups: string[];
  file_type: string;
  content_hash: string;
  ingested_at: string | null;
}

export interface IngestResult {
  source: string;
  chunks: number;
  skipped: boolean;
  pii_found: Record<string, number>;
  pii_action: string;
  file_type: string;
  content_hash: string;
  warnings: string[];
}

export type JobStatus = "queued" | "running" | "succeeded" | "failed";

export interface Job {
  id: string;
  kind: string;
  status: JobStatus;
  attempts: number;
  result: unknown;
  error: string | null;
  created_at: string;
  updated_at: string;
}

export interface UploadAccepted {
  job_id: string;
  source: string;
  status: JobStatus;
}

export interface Session {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
}

export interface SessionMessage {
  role: "user" | "assistant" | string;
  content: string;
  sources: Citation[];
  request_id: string | null;
  created_at: string;
}

export interface SessionDetail extends Session {
  messages: SessionMessage[];
}

export interface User {
  id: string;
  email: string;
  role: Role;
  groups: string[];
  disabled: boolean;
  created_at?: string;
}

export interface Group {
  id?: string;
  name: string;
  description: string;
}

export interface ApiKey {
  id: string;
  name: string;
  prefix: string;
  role?: Role | null;
  groups?: string[];
  created_at?: string;
  expires_at?: string | null;
  revoked?: boolean;
}

export interface CreatedApiKey {
  id: string;
  name: string;
  prefix: string;
  key: string;
}

export interface DayStat {
  day: string;
  requests: number;
  tokens: number;
  cost: number;
  [key: string]: string | number;
}

export interface Stats {
  documents: number;
  chunks: number;
  sessions: number;
  requests_24h: number;
  tokens_24h: number;
  cost_24h: number;
  cache_hit_rate: number;
  guard_blocks_24h: number;
  feedback: { up: number; down: number };
  by_day: DayStat[];
}

export interface AuditEntry {
  id?: string | number;
  at?: string;
  created_at?: string;
  actor?: string;
  user_id?: string;
  request_id?: string;
  action: string;
  target?: string;
  details?: Record<string, unknown>;
}

export interface EvalReport {
  id?: string;
  run_id?: string;
  summary?: Record<string, unknown>;
  dataset?: string;
  metrics: Record<string, number>;
  thresholds?: Record<string, number>;
  passed?: boolean;
  created_at?: string;
}

export interface Tenant {
  id: string;
  name: string;
  created_at: string;
  settings: Record<string, unknown>;
}
