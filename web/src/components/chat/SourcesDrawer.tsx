import { FileText } from "lucide-react";
import { useEffect, useRef } from "react";
import type { Citation } from "../../lib/types";
import { cn } from "../../lib/utils";
import { Drawer } from "../ui/Dialog";
import { Badge } from "../ui/primitives";

export function ScoreBar({ score }: { score: number }) {
  const pct = Math.max(0, Math.min(1, score)) * 100;
  return (
    <div className="flex items-center gap-2" title={`Relevance score ${score.toFixed(3)}`}>
      <div className="h-1.5 w-20 overflow-hidden rounded-full bg-muted">
        <div className="h-full rounded-full bg-primary" style={{ width: `${pct}%` }} />
      </div>
      <span className="font-mono text-xs tabular-nums text-muted-fg">{score.toFixed(2)}</span>
    </div>
  );
}

export function SourcesDrawer({
  open,
  onClose,
  citations,
  focus,
}: {
  open: boolean;
  onClose: () => void;
  citations: Citation[];
  focus: number | null;
}) {
  const refs = useRef<(HTMLLIElement | null)[]>([]);
  useEffect(() => {
    if (open && focus !== null) refs.current[focus]?.scrollIntoView({ block: "center", behavior: "smooth" });
  }, [open, focus]);

  return (
    <Drawer open={open} onClose={onClose} title={`Sources (${citations.length})`}>
      {citations.length === 0 ? (
        <p className="text-sm text-muted-fg">This answer did not cite any sources.</p>
      ) : (
        <ol className="space-y-3">
          {citations.map((c, i) => (
            <li
              key={`${c.chunk_id}-${i}`}
              ref={(el) => {
                refs.current[i] = el;
              }}
              className={cn("rounded-xl border p-4 transition", focus === i && "border-primary ring-2 ring-primary/20")}
            >
              <div className="flex items-start justify-between gap-3">
                <div className="flex min-w-0 items-start gap-2.5">
                  <span className="grid h-6 w-6 shrink-0 place-items-center rounded-md bg-primary/10 text-xs font-semibold text-primary">
                    {i + 1}
                  </span>
                  <div className="min-w-0">
                    <p className="flex items-center gap-1.5 truncate text-sm font-medium">
                      <FileText className="h-3.5 w-3.5 shrink-0 text-muted-fg" aria-hidden />
                      {c.source}
                    </p>
                    {c.label && c.label !== c.source && <p className="truncate text-xs text-muted-fg">{c.label}</p>}
                  </div>
                </div>
                <ScoreBar score={c.score} />
              </div>
              {c.quote && (
                <blockquote className="mt-3 border-l-2 border-primary/40 pl-3 text-sm leading-6 text-fg/90">{c.quote}</blockquote>
              )}
              <div className="mt-3">
                <Badge tone="neutral" className="font-mono">{c.chunk_id}</Badge>
              </div>
            </li>
          ))}
        </ol>
      )}
    </Drawer>
  );
}
