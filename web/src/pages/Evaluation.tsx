import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, FlaskConical, Play, XCircle } from "lucide-react";
import { useState } from "react";
import { Button } from "../components/ui/Button";
import { Badge, Card, CardHeader, EmptyState, PageHeader, SkeletonRows } from "../components/ui/primitives";
import { api } from "../lib/api";
import { toast } from "../lib/toast";
import type { EvalReport } from "../lib/types";
import { cn, formatDate } from "../lib/utils";

/**
 * Metrics we know how to label. Default thresholds mirror data/eval/thresholds.yaml (the CI gate) where it
 * sets one; the others are display targets. A report's own thresholds win when the server sends them.
 */
export const METRICS: { key: string; aliases: string[]; label: string; help: string; threshold: number }[] = [
  { key: "hit_rate", aliases: ["hit_rate", "hit_rate@k"], label: "Hit rate", help: "Answerable questions with a correct source in the top k", threshold: 0.8 },
  { key: "recall_at_k", aliases: ["recall_at_k", "recall@k", "recall"], label: "Recall@k", help: "Share of the expected sources found in the top k", threshold: 0.7 },
  { key: "mrr", aliases: ["mrr"], label: "MRR", help: "How high the first correct source ranks (1.0 = always first)", threshold: 0.5 },
  { key: "precision_at_k", aliases: ["precision_at_k", "precision@k", "precision"], label: "Precision@k", help: "Share of the top k that is relevant (capped at 1/k with one source per question)", threshold: 0.15 },
  { key: "faithfulness", aliases: ["faithfulness", "groundedness"], label: "Faithfulness", help: "Answer sentences supported by the cited chunks", threshold: 0.7 },
  { key: "judge_score", aliases: ["judge_score", "judge", "correctness"], label: "Judge score", help: "LLM-as-judge correctness of the answer (0 to 1)", threshold: 0.7 },
  { key: "refusal_accuracy", aliases: ["refusal_accuracy", "refusal"], label: "Refusal accuracy", help: "Unanswerable questions correctly refused", threshold: 0.8 },
];

export function metricRows(report: EvalReport) {
  return METRICS.map((m) => {
    const name = m.aliases.find((a) => a in (report.metrics ?? {}));
    const value = name !== undefined ? report.metrics[name] : undefined;
    const threshold = report.thresholds?.[name ?? m.key] ?? m.threshold;
    return { ...m, value, threshold, pass: value === undefined ? undefined : value >= threshold };
  });
}

function MetricBar({ value, threshold, pass }: { value?: number; threshold: number; pass?: boolean }) {
  return (
    <div className="relative mt-3 h-2.5 rounded-full bg-muted">
      {value !== undefined && (
        <div className={cn("h-full rounded-full", pass ? "bg-success" : "bg-danger")} style={{ width: `${Math.min(1, Math.max(0, value)) * 100}%` }} />
      )}
      <div className="absolute -top-1 h-[18px] w-0.5 rounded bg-fg/60" style={{ left: `${threshold * 100}%` }} title={`Threshold ${threshold}`} aria-hidden />
    </div>
  );
}

export function EvaluationPage() {
  const qc = useQueryClient();
  const runs = useQuery({ queryKey: ["eval-runs"], queryFn: api.evalRuns });
  const [latest, setLatest] = useState<EvalReport | null>(null);
  const run = useMutation({
    mutationFn: () => api.runEval("golden"),
    onSuccess: (r) => {
      setLatest(r);
      toast.success("Evaluation finished");
      qc.invalidateQueries({ queryKey: ["eval-runs"] });
    },
  });
  const sorted = [...(runs.data ?? [])].sort((a, b) => (b.created_at ?? "").localeCompare(a.created_at ?? ""));
  const report = latest ?? sorted[0] ?? null;
  const rows = report ? metricRows(report) : [];
  const failing = rows.filter((r) => r.pass === false).length;

  return (
    <div className="mx-auto max-w-6xl px-4 py-6 sm:px-6 lg:py-8">
      <PageHeader
        title="Evaluation"
        description="Score retrieval and answers against the golden question set. CI runs the same check and fails the build below threshold."
        actions={<Button onClick={() => run.mutate()} loading={run.isPending} icon={<Play className="h-4 w-4" />}>Run evaluation</Button>}
      />

      {runs.isLoading ? (
        <Card><SkeletonRows /></Card>
      ) : !report ? (
        <Card>
          <EmptyState icon={<FlaskConical className="h-6 w-6" />} title="No evaluation runs yet" description="Run the golden dataset to get your first baseline." />
        </Card>
      ) : (
        <>
          <div className="mb-4 flex flex-wrap items-center gap-2 text-sm">
            {failing === 0 ? (
              <Badge tone="success" className="text-xs"><CheckCircle2 className="h-3.5 w-3.5" /> All metrics pass</Badge>
            ) : (
              <Badge tone="danger" className="text-xs"><XCircle className="h-3.5 w-3.5" /> {failing} below threshold</Badge>
            )}
            <span className="text-muted-fg">dataset {report.dataset ?? "golden"} · {formatDate(report.created_at)}</span>
          </div>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {rows.map((r) => (
              <Card key={r.key} className="p-4">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <p className="text-sm font-semibold">{r.label}</p>
                    <p className="mt-0.5 text-xs text-muted-fg">{r.help}</p>
                  </div>
                  {r.pass === undefined ? (
                    <Badge>n/a</Badge>
                  ) : r.pass ? (
                    <Badge tone="success"><CheckCircle2 className="h-3 w-3" /> pass</Badge>
                  ) : (
                    <Badge tone="danger"><XCircle className="h-3 w-3" /> fail</Badge>
                  )}
                </div>
                <p className="mt-3 text-2xl font-semibold tabular-nums">{r.value === undefined ? "–" : r.value.toFixed(3)}</p>
                <MetricBar value={r.value} threshold={r.threshold} pass={r.pass} />
                <p className="mt-1.5 text-[11px] text-muted-fg">threshold {r.threshold}</p>
              </Card>
            ))}
          </div>
        </>
      )}

      {sorted.length > 0 && (
        <Card className="mt-6">
          <CardHeader title="Run history" />
          <ul className="divide-y">
            {sorted.slice(0, 10).map((r, i) => {
              const fails = metricRows(r).filter((m) => m.pass === false).length;
              return (
                <li key={r.id ?? i} className="flex flex-wrap items-center justify-between gap-2 px-5 py-3 text-sm">
                  <span className="font-mono text-xs text-muted-fg">{r.id ?? `run ${i + 1}`}</span>
                  <span className="text-muted-fg">{formatDate(r.created_at)}</span>
                  {fails ? <Badge tone="danger">{fails} failing</Badge> : <Badge tone="success">pass</Badge>}
                </li>
              );
            })}
          </ul>
        </Card>
      )}
    </div>
  );
}
