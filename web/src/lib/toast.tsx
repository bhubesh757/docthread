import { AlertTriangle, CheckCircle2, Info as InfoIcon, X } from "lucide-react";
import { useEffect, useState } from "react";
import { ApiError } from "./api";
import { cn } from "./utils";

export type ToastKind = "success" | "error" | "info";
export interface ToastItem {
  id: number;
  kind: ToastKind;
  title: string;
  detail?: string;
}

// A tiny global emitter so non-React code (the React Query cache) can raise toasts.
let nextId = 1;
const subscribers = new Set<(t: ToastItem) => void>();

function emit(kind: ToastKind, title: string, detail?: string): void {
  const item = { id: nextId++, kind, title, detail };
  subscribers.forEach((fn) => fn(item));
}

export const toast = {
  success: (title: string, detail?: string) => emit("success", title, detail),
  info: (title: string, detail?: string) => emit("info", title, detail),
  error: (title: string, detail?: string) => emit("error", title, detail),
  /** Toast an unknown error; ApiErrors show the stable code and request id for support tickets. */
  fromError: (e: unknown, fallback = "Something went wrong") => {
    if (e instanceof ApiError) {
      const rid = e.requestId ? ` · request ${e.requestId}` : "";
      emit("error", e.message || fallback, `${e.code}${e.status ? ` (${e.status})` : ""}${rid}`);
    } else if ((e as Error)?.name !== "AbortError") {
      emit("error", fallback, (e as Error)?.message);
    }
  },
};

const ICONS = { success: CheckCircle2, error: AlertTriangle, info: InfoIcon };

export function Toaster() {
  const [items, setItems] = useState<ToastItem[]>([]);

  useEffect(() => {
    const add = (t: ToastItem) => {
      setItems((cur) => [...cur.slice(-3), t]);
      window.setTimeout(() => setItems((cur) => cur.filter((x) => x.id !== t.id)), t.kind === "error" ? 7000 : 3500);
    };
    subscribers.add(add);
    return () => {
      subscribers.delete(add);
    };
  }, []);

  return (
    <div
      aria-live="polite"
      className="pointer-events-none fixed bottom-4 right-4 z-[60] flex w-[min(380px,calc(100vw-2rem))] flex-col gap-2"
    >
      {items.map((t) => {
        const Icon = ICONS[t.kind];
        return (
          <div
            key={t.id}
            role={t.kind === "error" ? "alert" : "status"}
            className="card pointer-events-auto flex animate-fade-in items-start gap-3 p-3 shadow-pop"
          >
            <Icon
              className={cn(
                "mt-0.5 h-5 w-5 shrink-0",
                t.kind === "success" && "text-success",
                t.kind === "error" && "text-danger",
                t.kind === "info" && "text-primary",
              )}
              aria-hidden
            />
            <div className="min-w-0 flex-1">
              <p className="text-sm font-medium">{t.title}</p>
              {t.detail && <p className="mt-0.5 break-words text-xs text-muted-fg">{t.detail}</p>}
            </div>
            <button
              type="button"
              aria-label="Dismiss notification"
              className="rounded p-1 text-muted-fg hover:bg-muted"
              onClick={() => setItems((cur) => cur.filter((x) => x.id !== t.id))}
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        );
      })}
    </div>
  );
}
