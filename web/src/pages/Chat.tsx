import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowUp, Check, MessageSquarePlus, PanelLeft, Pencil, Sparkles, Square, Trash2, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { MessageView } from "../components/chat/MessageView";
import { SourcesDrawer } from "../components/chat/SourcesDrawer";
import type { ChatMessage } from "../components/chat/types";
import { fromSessionMessages, useChat } from "../components/chat/useChat";
import { Button } from "../components/ui/Button";
import { ConfirmDialog } from "../components/ui/Dialog";
import { Skeleton } from "../components/ui/primitives";
import { api } from "../lib/api";
import { getSessionTitles, setSessionTitle } from "../lib/settings";
import { toast } from "../lib/toast";
import type { Session } from "../lib/types";
import { cn, relativeTime } from "../lib/utils";

export const EXAMPLE_QUESTIONS = [
  "When is a late fee charged, and is it capped?",
  "What does smart meter error E-317 mean and who handles it?",
  "How fast is a field crew dispatched for a SEV2 outage?",
  "What protections does the Hardship Plan give a customer?",
];

function SessionList({
  activeId,
  onSelect,
  onNew,
}: {
  activeId: string | null;
  onSelect: (id: string | null) => void;
  onNew: () => void;
}) {
  const qc = useQueryClient();
  const sessions = useQuery({ queryKey: ["sessions"], queryFn: api.listSessions });
  const [titles, setTitles] = useState(getSessionTitles);
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [toDelete, setToDelete] = useState<Session | null>(null);
  const del = useMutation({
    mutationFn: (id: string) => api.deleteSession(id),
    onSuccess: (_d, id) => {
      setSessionTitle(id, null);
      qc.invalidateQueries({ queryKey: ["sessions"] });
      if (id === activeId) onSelect(null);
      setToDelete(null);
      toast.success("Conversation deleted");
    },
  });

  const saveTitle = (id: string) => {
    setSessionTitle(id, draft.trim() || null);
    setTitles(getSessionTitles());
    setEditing(null);
  };

  const sorted = useMemo(
    () => [...(sessions.data ?? [])].sort((a, b) => (b.updated_at ?? "").localeCompare(a.updated_at ?? "")),
    [sessions.data],
  );

  return (
    <div className="flex h-full flex-col">
      <div className="p-3">
        <Button className="w-full" onClick={onNew} icon={<MessageSquarePlus className="h-4 w-4" />}>
          New chat
        </Button>
      </div>
      <p className="px-4 pb-1 text-[11px] font-medium uppercase tracking-wide text-muted-fg">Conversations</p>
      <ul className="flex-1 space-y-0.5 overflow-y-auto px-2 pb-3 scrollbar-thin" aria-label="Conversations">
        {sessions.isLoading && [0, 1, 2].map((i) => <Skeleton key={i} className="mx-1 my-1 h-9" />)}
        {sessions.data && sorted.length === 0 && <li className="px-3 py-4 text-xs text-muted-fg">No conversations yet.</li>}
        {sorted.map((s) => {
          const title = titles[s.id] || s.title || "Untitled conversation";
          const active = s.id === activeId;
          return (
            <li key={s.id} className={cn("group rounded-lg", active ? "bg-primary/10" : "hover:bg-muted")}>
              {editing === s.id ? (
                <form
                  className="flex items-center gap-1 p-1"
                  onSubmit={(e) => {
                    e.preventDefault();
                    saveTitle(s.id);
                  }}
                >
                  <input
                    autoFocus
                    value={draft}
                    onChange={(e) => setDraft(e.target.value)}
                    onKeyDown={(e) => e.key === "Escape" && setEditing(null)}
                    aria-label="Conversation name"
                    className="field h-8 text-xs"
                  />
                  <button type="submit" aria-label="Save name" className="rounded p-1 text-success hover:bg-muted">
                    <Check className="h-4 w-4" />
                  </button>
                  <button type="button" aria-label="Cancel rename" onClick={() => setEditing(null)} className="rounded p-1 text-muted-fg hover:bg-muted">
                    <X className="h-4 w-4" />
                  </button>
                </form>
              ) : (
                <div className="flex items-center">
                  <button
                    type="button"
                    onClick={() => onSelect(s.id)}
                    className={cn("min-w-0 flex-1 px-3 py-2 text-left", active ? "text-primary" : "text-fg")}
                    aria-current={active ? "true" : undefined}
                  >
                    <span className="block truncate text-sm font-medium">{title}</span>
                    <span className="block text-[11px] text-muted-fg">
                      {s.message_count ?? 0} messages · {relativeTime(s.updated_at)}
                    </span>
                  </button>
                  <div className="flex pr-1 opacity-100 transition sm:opacity-0 sm:group-hover:opacity-100 sm:group-focus-within:opacity-100">
                    <button
                      type="button"
                      aria-label={`Rename ${title}`}
                      onClick={() => {
                        setDraft(title);
                        setEditing(s.id);
                      }}
                      className="rounded p-1.5 text-muted-fg hover:bg-card hover:text-fg"
                    >
                      <Pencil className="h-3.5 w-3.5" />
                    </button>
                    <button
                      type="button"
                      aria-label={`Delete ${title}`}
                      onClick={() => setToDelete(s)}
                      className="rounded p-1.5 text-muted-fg hover:bg-card hover:text-danger"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>
              )}
            </li>
          );
        })}
      </ul>
      <ConfirmDialog
        open={!!toDelete}
        onClose={() => setToDelete(null)}
        onConfirm={() => toDelete && del.mutate(toDelete.id)}
        loading={del.isPending}
        title="Delete conversation?"
        description="Its messages are removed from the server-side memory. This cannot be undone."
      />
    </div>
  );
}

export function Composer({
  onSend,
  onStop,
  streaming,
  initial = "",
}: {
  onSend: (q: string) => void;
  onStop: () => void;
  streaming: boolean;
  initial?: string;
}) {
  const [value, setValue] = useState(initial);
  const ref = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
  }, [value]);

  const submit = () => {
    if (!value.trim() || streaming) return;
    onSend(value);
    setValue("");
  };

  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      submit();
    }
  };

  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
      className="card flex items-end gap-2 p-2 shadow-pop focus-within:ring-2 focus-within:ring-ring/40"
    >
      <textarea
        ref={ref}
        rows={1}
        value={value}
        onChange={(e) => setValue(e.target.value)}
        onKeyDown={onKey}
        placeholder="Ask about your documents..."
        aria-label="Your question"
        className="max-h-[200px] min-h-[40px] flex-1 resize-none bg-transparent px-2 py-2 text-sm outline-none placeholder:text-muted-fg"
      />
      {streaming ? (
        <Button variant="outline" size="icon" onClick={onStop} aria-label="Stop generating" title="Stop">
          <Square className="h-4 w-4 fill-current" />
        </Button>
      ) : (
        <Button type="submit" size="icon" disabled={!value.trim()} aria-label="Send question">
          <ArrowUp className="h-4 w-4" />
        </Button>
      )}
    </form>
  );
}

export function ChatPage() {
  const qc = useQueryClient();
  const [params, setParams] = useSearchParams();
  const sessionId = params.get("session");
  const [panelOpen, setPanelOpen] = useState(false);
  const [drawer, setDrawer] = useState<{ msg: ChatMessage; index: number } | null>(null);
  const createdByStream = useRef<string | null>(null);
  const bottom = useRef<HTMLDivElement>(null);

  const selectSession = useCallback(
    (id: string | null) => {
      setParams(id ? { session: id } : {}, { replace: false });
      setPanelOpen(false);
    },
    [setParams],
  );

  const { messages, setMessages, streaming, send, stop, patch } = useChat({
    sessionId,
    onSession: (id) => {
      createdByStream.current = id;
      setParams({ session: id }, { replace: true });
    },
  });

  // "?new=1" (command palette) starts a fresh conversation.
  useEffect(() => {
    if (params.get("new")) {
      setMessages([]);
      setParams({}, { replace: true });
    }
  }, [params, setMessages, setParams]);

  // Load history when the user opens a saved conversation (not when the stream just created it).
  const history = useQuery({
    queryKey: ["session", sessionId],
    queryFn: () => api.getSession(sessionId!),
    enabled: !!sessionId && createdByStream.current !== sessionId,
  });
  useEffect(() => {
    if (!sessionId) {
      if (!streaming) setMessages([]);
      return;
    }
    if (history.data && createdByStream.current !== sessionId) setMessages(fromSessionMessages(history.data.messages ?? []));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId, history.data]);

  useEffect(() => {
    if (!streaming) qc.invalidateQueries({ queryKey: ["sessions"] });
  }, [streaming, qc]);

  useEffect(() => {
    bottom.current?.scrollIntoView({ block: "end" });
  }, [messages]);

  const feedback = useMutation({
    mutationFn: ({ msg, rating }: { msg: ChatMessage; rating: "up" | "down" }) => api.feedback(msg.requestId!, rating),
    onSuccess: (_d, { msg, rating }) => {
      patch(msg.id, () => ({ feedback: rating }));
      toast.success("Thanks for the feedback");
    },
  });

  const newChat = () => {
    createdByStream.current = null;
    setMessages([]);
    selectSession(null);
  };

  const empty = messages.length === 0 && !history.isLoading;

  return (
    <div className="flex h-full">
      <aside className="hidden w-72 shrink-0 border-r bg-card/50 lg:block">
        <SessionList activeId={sessionId} onSelect={selectSession} onNew={newChat} />
      </aside>
      {panelOpen && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div className="absolute inset-0 bg-black/40" onClick={() => setPanelOpen(false)} aria-hidden />
          <aside className="absolute left-0 top-0 h-full w-80 max-w-[85vw] animate-fade-in border-r bg-card">
            <SessionList activeId={sessionId} onSelect={selectSession} onNew={newChat} />
          </aside>
        </div>
      )}

      <section className="flex min-w-0 flex-1 flex-col">
        <div className="flex items-center gap-2 border-b px-3 py-2 lg:hidden">
          <Button variant="ghost" size="sm" onClick={() => setPanelOpen(true)} icon={<PanelLeft className="h-4 w-4" />}>
            Conversations
          </Button>
          <div className="flex-1" />
          <Button variant="ghost" size="sm" onClick={newChat} icon={<MessageSquarePlus className="h-4 w-4" />}>
            New
          </Button>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto scrollbar-thin" aria-live="polite">
          <div className="mx-auto w-full max-w-3xl px-4 py-6 sm:px-6">
            {history.isLoading && sessionId && (
              <div className="space-y-4">
                <Skeleton className="ml-auto h-10 w-2/3" />
                <Skeleton className="h-28 w-full" />
              </div>
            )}
            {empty && (
              <div className="flex flex-col items-center pt-[8vh] text-center">
                <div className="grid h-14 w-14 place-items-center rounded-2xl bg-gradient-to-br from-primary to-accent text-white shadow-pop">
                  <Sparkles className="h-6 w-6" />
                </div>
                <h1 className="mt-5 text-2xl font-semibold tracking-tight">What do you want to know?</h1>
                <p className="mt-2 max-w-md text-sm text-muted-fg">
                  Answers come from your knowledge base, with numbered citations you can open. Try the Brightvale Energy sample data:
                </p>
                <div className="mt-8 grid w-full gap-3 sm:grid-cols-2">
                  {EXAMPLE_QUESTIONS.map((q) => (
                    <button
                      key={q}
                      type="button"
                      onClick={() => send(q)}
                      className="card p-4 text-left text-sm transition hover:-translate-y-0.5 hover:border-primary/40 hover:shadow-pop"
                    >
                      {q}
                    </button>
                  ))}
                </div>
              </div>
            )}
            <div className="space-y-6">
              {messages.map((m, i) => (
                <MessageView
                  key={m.id}
                  message={m}
                  isLast={i === messages.length - 1}
                  onCitation={(msg, index) => setDrawer({ msg, index })}
                  onFeedback={(msg, rating) => feedback.mutate({ msg, rating })}
                  onFollowUp={send}
                />
              ))}
            </div>
            <div ref={bottom} />
          </div>
        </div>

        <div className="mx-auto w-full max-w-3xl px-4 pb-4 sm:px-6">
          <Composer onSend={send} onStop={stop} streaming={streaming} />
          <p className="mt-2 text-center text-[11px] text-muted-fg">
            Enter to send · Shift+Enter for a new line · answers can be wrong, check the sources
          </p>
        </div>
      </section>

      <SourcesDrawer
        open={!!drawer}
        onClose={() => setDrawer(null)}
        citations={drawer?.msg.citations ?? []}
        focus={drawer?.index ?? null}
      />
    </div>
  );
}
