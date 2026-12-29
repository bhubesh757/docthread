import { useEffect, useState } from "react";
import { Skeleton } from "../ui/primitives";

/** Placeholder shown while an answer is being generated: skeleton lines, the current step and a timer. */
export function Generating({ retrieved }: { retrieved?: number }) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const id = setInterval(() => setSeconds((s) => s + 1), 1000);
    return () => clearInterval(id);
  }, []);

  const step = retrieved === undefined ? "Searching your documents" : "Writing the answer";
  return (
    <div className="space-y-2" aria-label="Thinking">
      <div className="flex items-center gap-2 text-xs text-muted-fg">
        <span className="h-3 w-3 animate-spin rounded-full border-2 border-primary/30 border-t-primary" aria-hidden />
        <span role="status">{step}...</span>
        <span aria-hidden>{seconds}s</span>
      </div>
      <Skeleton className="h-3 w-full" />
      <Skeleton className="h-3 w-5/6" />
      <Skeleton className="h-3 w-2/3" />
    </div>
  );
}
