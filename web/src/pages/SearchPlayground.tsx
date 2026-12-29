import { useMutation } from "@tanstack/react-query";
import { Clock, FileText, Search as SearchIcon, Sparkles } from "lucide-react";
import { useState, type FormEvent } from "react";
import { ScoreBar } from "../components/chat/SourcesDrawer";
import { Button } from "../components/ui/Button";
import { Badge, Card, CardHeader, EmptyState, Field, Input, PageHeader, Select, SkeletonRows } from "../components/ui/primitives";
import { api } from "../lib/api";

const TRANSFORMS = [
  { id: "", label: "Server default" },
  { id: "none", label: "None (raw query)" },
  { id: "rewrite", label: "Rewrite" },
  { id: "multi-query", label: "Multi-query" },
  { id: "hyde", label: "HyDE (hypothetical answer)" },
  { id: "decompose", label: "Decompose into sub-questions" },
];

const RETRIEVER_TONE: Record<string, "primary" | "accent" | "success" | "neutral"> = {
  hybrid: "primary",
  vector: "accent",
  dense: "accent",
  bm25: "success",
  keyword: "success",
};

export function SearchPage() {
  const [query, setQuery] = useState("late fee cap");
  const [topK, setTopK] = useState(5);
  const [transform, setTransform] = useState("");
  const search = useMutation({ mutationFn: api.search });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (query.trim()) search.mutate({ query: query.trim(), top_k: topK, transform: transform || undefined });
  };

  const maxScore = Math.max(1e-9, ...(search.data?.results ?? []).map((r) => r.score));

  return (
    <div className="mx-auto max-w-5xl px-4 py-6 sm:px-6 lg:py-8">
      <PageHeader title="Search playground" description="See exactly what the retriever returns before the LLM writes an answer. Results respect your tenant and groups." />
      <Card className="p-5">
        <form onSubmit={submit} className="grid gap-4 md:grid-cols-[1fr_120px_220px_auto] md:items-end">
          <Field label="Query" htmlFor="q">
            <div className="relative">
              <SearchIcon className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-fg" aria-hidden />
              <Input id="q" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="e.g. outage compensation" className="pl-9" />
            </div>
          </Field>
          <Field label="Top k" htmlFor="topk">
            <Input id="topk" type="number" min={1} max={50} value={topK} onChange={(e) => setTopK(Math.max(1, Math.min(50, Number(e.target.value) || 1)))} />
          </Field>
          <Field label="Query transform" htmlFor="transform">
            <Select id="transform" value={transform} onChange={(e) => setTransform(e.target.value)}>
              {TRANSFORMS.map((t) => (
                <option key={t.id} value={t.id}>{t.label}</option>
              ))}
            </Select>
          </Field>
          <Button type="submit" loading={search.isPending} icon={<SearchIcon className="h-4 w-4" />}>
            Search
          </Button>
        </form>
      </Card>

      {search.data && (
        <div className="mt-6 flex flex-wrap items-center gap-2 text-xs text-muted-fg">
          <span className="inline-flex items-center gap-1"><Clock className="h-3.5 w-3.5" /> {Math.round(search.data.latency_ms)} ms</span>
          <span>·</span>
          <span>{search.data.results.length} results</span>
          {search.data.queries?.length > 0 && (
            <>
              <span>·</span>
              <span className="inline-flex items-center gap-1"><Sparkles className="h-3.5 w-3.5 text-primary" /> queries sent:</span>
              {search.data.queries.map((q) => (
                <Badge key={q} tone="primary" className="font-normal">{q}</Badge>
              ))}
            </>
          )}
        </div>
      )}

      <Card className="mt-4">
        <CardHeader title="Results" description="Scores are fused hybrid scores (reciprocal rank fusion of vector and BM25 rankings)" />
        {search.isPending ? (
          <SkeletonRows rows={5} />
        ) : !search.data ? (
          <EmptyState icon={<SearchIcon className="h-6 w-6" />} title="Run a search" description="Try 'E-317 tamper', 'SEV1 dispatch time' or 'hardship disconnection'." />
        ) : search.data.results.length === 0 ? (
          <EmptyState title="No results" description="Nothing in your visible groups matched. Try another wording or a different transform." />
        ) : (
          <ol className="divide-y">
            {search.data.results.map((r, i) => (
              <li key={`${r.chunk_id}-${i}`} className="px-5 py-4">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div className="flex min-w-0 items-center gap-2">
                    <span className="grid h-6 w-6 shrink-0 place-items-center rounded-md bg-muted text-xs font-semibold">{i + 1}</span>
                    <FileText className="h-4 w-4 shrink-0 text-muted-fg" aria-hidden />
                    <span className="truncate text-sm font-medium">{r.label || r.source}</span>
                    <Badge tone={RETRIEVER_TONE[r.retriever] ?? "neutral"}>{r.retriever}</Badge>
                  </div>
                  <ScoreBar score={r.score / maxScore} />
                </div>
                <p className="mt-2 line-clamp-4 text-sm leading-6 text-fg/85">{r.text}</p>
                <div className="mt-2 flex flex-wrap gap-1.5">
                  <Badge className="font-mono">{r.chunk_id}</Badge>
                  <Badge className="font-mono" title="Raw score">score {r.score.toFixed(4)}</Badge>
                  {Object.entries(r.metadata ?? {})
                    .filter(([k]) => ["page", "section", "file_type"].includes(k))
                    .map(([k, v]) => (
                      <Badge key={k}>{k}: {String(v)}</Badge>
                    ))}
                </div>
              </li>
            ))}
          </ol>
        )}
      </Card>
    </div>
  );
}
