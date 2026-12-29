import { AlertTriangle, Bot, Check, Copy, Database, Sparkles, ThumbsDown, ThumbsUp, User, Zap } from "lucide-react";
import { useState } from "react";
import { copyText, cn, formatPercent } from "../../lib/utils";
import { Badge } from "../ui/primitives";
import { Markdown } from "./Markdown";
import { followUps, type ChatMessage } from "./types";

function confidenceTone(c: number) {
  if (c >= 0.7) return "success" as const;
  if (c >= 0.4) return "warning" as const;
  return "danger" as const;
}

export function MessageView({
  message,
  onCitation,
  onFeedback,
  onFollowUp,
  isLast,
}: {
  message: ChatMessage;
  onCitation: (msg: ChatMessage, index: number) => void;
  onFeedback: (msg: ChatMessage, rating: "up" | "down") => void;
  onFollowUp: (q: string) => void;
  isLast: boolean;
}) {
  const [copied, setCopied] = useState(false);

  if (message.role === "user") {
    return (
      <div className="flex justify-end gap-3">
        <div className="max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-tr-md bg-primary px-4 py-2.5 text-sm text-primary-fg shadow-sm">
          {message.content}
        </div>
        <div className="mt-0.5 hidden h-8 w-8 shrink-0 place-items-center rounded-full bg-muted text-muted-fg sm:grid" aria-hidden>
          <User className="h-4 w-4" />
        </div>
      </div>
    );
  }

  const a = message.answer;
  const streaming = message.status === "streaming";
  const suggestions = isLast && message.status === "done" ? followUps(a, message.citations) : [];

  return (
    <div className="flex gap-3">
      <div className="mt-0.5 hidden h-8 w-8 shrink-0 place-items-center rounded-full bg-gradient-to-br from-primary to-accent text-white sm:grid" aria-hidden>
        <Bot className="h-4 w-4" />
      </div>
      <div className="min-w-0 flex-1">
        <div className="mb-2 flex flex-wrap items-center gap-1.5">
          {message.route && (
            <Badge tone="primary" className="capitalize">
              <Database className="h-3 w-3" aria-hidden /> {message.route}
            </Badge>
          )}
          {a && (
            <Badge tone={confidenceTone(a.confidence)} title="Answer confidence">
              {formatPercent(a.confidence)} confidence
            </Badge>
          )}
          {a?.cached && (
            <Badge tone="accent">
              <Zap className="h-3 w-3" aria-hidden /> cached
            </Badge>
          )}
          {streaming && message.retrieved !== undefined && (
            <span className="text-xs text-muted-fg">Read {message.retrieved} passages...</span>
          )}
          {a && <span className="text-xs text-muted-fg">{Math.round(a.latency_ms)} ms</span>}
        </div>

        {message.status === "error" ? (
          <div role="alert" className="flex items-start gap-2 rounded-xl border border-danger/30 bg-danger/5 px-4 py-3 text-sm text-danger">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" /> {message.error ?? "The answer failed."}
          </div>
        ) : (
          <div className={cn("rounded-2xl rounded-tl-md border bg-card px-4 py-3 shadow-card", streaming && !message.content && "py-4")}>
            {message.content ? (
              <Markdown content={message.content} chunkIds={message.citations.map((c) => c.chunk_id)} citationCount={message.citations.length} onCitation={(i) => onCitation(message, i)} />
            ) : streaming ? (
              <div className="flex gap-1" aria-label="Thinking">
                {[0, 1, 2].map((i) => (
                  <span key={i} className="h-2 w-2 animate-pulse rounded-full bg-primary/60" style={{ animationDelay: `${i * 150}ms` }} />
                ))}
              </div>
            ) : null}
            {streaming && message.content && <span className="ml-0.5 inline-block h-4 w-2 animate-blink bg-primary align-middle" aria-hidden />}
            {message.status === "stopped" && <p className="mt-2 text-xs italic text-muted-fg">Stopped by you.</p>}
          </div>
        )}

        {a && !a.grounded && (
          <div className="mt-2 flex items-start gap-2 rounded-lg border border-warning/30 bg-warning/5 px-3 py-2 text-xs text-warning">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            Parts of this answer may not be supported by the sources (grounding score {a.grounding_score.toFixed(2)}). Check the citations.
          </div>
        )}

        {message.citations.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-1.5">
            {message.citations.map((c, i) => (
              <button
                key={`${c.chunk_id}-${i}`}
                type="button"
                onClick={() => onCitation(message, i)}
                className="inline-flex max-w-[220px] items-center gap-1.5 rounded-lg border bg-card px-2 py-1 text-xs text-muted-fg transition hover:border-primary/50 hover:text-fg"
              >
                <span className="font-semibold text-primary">[{i + 1}]</span>
                <span className="truncate">{c.source}</span>
              </button>
            ))}
          </div>
        )}

        {message.status === "done" && (
          <div className="mt-2 flex items-center gap-1 text-muted-fg">
            <button
              type="button"
              aria-label="Copy answer"
              onClick={async () => {
                if (await copyText(message.content)) {
                  setCopied(true);
                  window.setTimeout(() => setCopied(false), 1500);
                }
              }}
              className="rounded-md p-1.5 hover:bg-muted hover:text-fg"
            >
              {copied ? <Check className="h-4 w-4 text-success" /> : <Copy className="h-4 w-4" />}
            </button>
            <button
              type="button"
              aria-label="Good answer"
              aria-pressed={message.feedback === "up"}
              disabled={!message.requestId}
              onClick={() => onFeedback(message, "up")}
              className={cn("rounded-md p-1.5 hover:bg-muted hover:text-fg", message.feedback === "up" && "text-success")}
            >
              <ThumbsUp className="h-4 w-4" />
            </button>
            <button
              type="button"
              aria-label="Bad answer"
              aria-pressed={message.feedback === "down"}
              disabled={!message.requestId}
              onClick={() => onFeedback(message, "down")}
              className={cn("rounded-md p-1.5 hover:bg-muted hover:text-fg", message.feedback === "down" && "text-danger")}
            >
              <ThumbsDown className="h-4 w-4" />
            </button>
          </div>
        )}

        {suggestions.length > 0 && (
          <div className="mt-3 flex flex-wrap gap-2">
            {suggestions.map((s) => (
              <button
                key={s}
                type="button"
                onClick={() => onFollowUp(s)}
                className="inline-flex items-center gap-1.5 rounded-full border bg-card px-3 py-1.5 text-xs text-fg shadow-sm transition hover:border-primary/50 hover:bg-primary/5"
              >
                <Sparkles className="h-3 w-3 text-primary" aria-hidden /> {s}
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
