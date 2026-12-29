import { useCallback, useRef, useState } from "react";
import { api as defaultApi, ApiError, type DocThreadApi } from "../../lib/api";
import type { Answer, SessionMessage, StreamEvent } from "../../lib/types";
import type { ChatMessage } from "./types";

let seq = 0;
const nextId = () => `m${Date.now().toString(36)}${(seq++).toString(36)}`;

export function fromSessionMessages(messages: SessionMessage[]): ChatMessage[] {
  return messages.map((m) => ({
    id: nextId(),
    role: m.role === "user" ? "user" : "assistant",
    content: m.content,
    citations: m.sources ?? [],
    status: "done",
    requestId: m.request_id ?? undefined,
  }));
}

/**
 * Chat state + streaming. `send` posts the question with stream=true and folds each SSE event into the
 * assistant message; `stop` aborts the fetch (the server sees the client disconnect and stops generating).
 */
export function useChat(opts: { sessionId: string | null; onSession?: (id: string) => void; client?: DocThreadApi }) {
  const client = opts.client ?? defaultApi;
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [streaming, setStreaming] = useState(false);
  const controller = useRef<AbortController | null>(null);
  const sessionRef = useRef(opts.sessionId);
  sessionRef.current = opts.sessionId;
  const onSessionRef = useRef(opts.onSession);
  onSessionRef.current = opts.onSession;

  const patch = useCallback((id: string, fn: (m: ChatMessage) => Partial<ChatMessage>) => {
    setMessages((cur) => cur.map((m) => (m.id === id ? { ...m, ...fn(m) } : m)));
  }, []);

  const apply = useCallback(
    (id: string, ev: StreamEvent) => {
      switch (ev.event) {
        case "meta":
          patch(id, () => ({ requestId: ev.data.request_id }));
          if (ev.data.session_id && ev.data.session_id !== sessionRef.current) onSessionRef.current?.(ev.data.session_id);
          break;
        case "route":
          patch(id, () => ({ route: ev.data.route }));
          break;
        case "retrieval":
          patch(id, () => ({ retrieved: ev.data.count }));
          break;
        case "token":
          patch(id, (m) => ({ content: m.content + ev.data.text }));
          break;
        case "sources":
          patch(id, () => ({ citations: ev.data.citations ?? [] }));
          break;
        case "done": {
          const a: Answer = ev.data;
          patch(id, (m) => ({
            answer: a,
            content: a.answer || m.content,
            citations: a.citations?.length ? a.citations : m.citations,
            route: a.route || m.route,
            requestId: a.request_id || m.requestId,
            status: "done",
          }));
          break;
        }
        case "error":
          patch(id, () => ({ status: "error", error: ev.data.message || ev.data.code }));
          break;
      }
    },
    [patch],
  );

  const send = useCallback(
    async (question: string) => {
      const q = question.trim();
      if (!q || controller.current) return;
      const assistantId = nextId();
      setMessages((cur) => [
        ...cur,
        { id: nextId(), role: "user", content: q, citations: [], status: "done" },
        { id: assistantId, role: "assistant", content: "", citations: [], status: "streaming" },
      ]);
      const ctrl = new AbortController();
      controller.current = ctrl;
      setStreaming(true);
      try {
        await client.chatStream({ question: q, session_id: sessionRef.current }, (ev) => apply(assistantId, ev), ctrl.signal);
        // A stream that ends without `done` or `error` keeps what arrived.
        patch(assistantId, (m) => (m.status === "streaming" ? { status: "done" } : {}));
      } catch (e) {
        if ((e as Error)?.name === "AbortError") {
          patch(assistantId, () => ({ status: "stopped" }));
        } else {
          const msg = e instanceof ApiError ? `${e.message}${e.requestId ? ` (request ${e.requestId})` : ""}` : String(e);
          patch(assistantId, () => ({ status: "error", error: msg }));
        }
      } finally {
        controller.current = null;
        setStreaming(false);
      }
    },
    [apply, client, patch],
  );

  const stop = useCallback(() => controller.current?.abort(), []);

  return { messages, setMessages, streaming, send, stop, patch };
}
