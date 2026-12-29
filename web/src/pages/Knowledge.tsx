import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, CloudUpload, FileText, Loader2, RefreshCw, Trash2, XCircle } from "lucide-react";
import { Fragment, useEffect, useRef, useState, type DragEvent } from "react";
import { Button } from "../components/ui/Button";
import { ConfirmDialog } from "../components/ui/Dialog";
import { Badge, Card, CardHeader, EmptyState, PageHeader, SkeletonRows, Table, Td, Th } from "../components/ui/primitives";
import { api, isAccepted } from "../lib/api";
import { toast } from "../lib/toast";
import type { DocumentInfo, Job } from "../lib/types";
import { cn, fileType, formatDate, relativeTime } from "../lib/utils";

const ACCEPT = ".pdf,.md,.markdown,.txt,.html,.htm,.docx,.csv,.xlsx,.json,.png,.jpg,.jpeg";

interface UploadItem {
  key: string;
  name: string;
  size: number;
  status: "uploading" | "queued" | "running" | "succeeded" | "failed";
  jobId?: string;
  detail?: string;
}

function JobPoller({ item, onUpdate }: { item: UploadItem; onUpdate: (patch: Partial<UploadItem>) => void }) {
  const done = item.status === "succeeded" || item.status === "failed";
  const job = useQuery({
    queryKey: ["job", item.jobId],
    queryFn: () => api.getJob(item.jobId!),
    enabled: !!item.jobId && !done,
    refetchInterval: (q) => {
      const s = (q.state.data as Job | undefined)?.status;
      return s === "succeeded" || s === "failed" ? false : 1000;
    },
    meta: { silent: true },
  });
  const status = job.data?.status;
  const result = job.data?.result as { chunks?: number; skipped?: boolean } | undefined;
  const error = job.data?.error;
  useEffect(() => {
    if (!status || status === item.status) return;
    const detail =
      status === "succeeded"
        ? result?.skipped
          ? "Unchanged, skipped"
          : `${result?.chunks ?? "?"} chunks indexed`
        : status === "failed"
          ? (error ?? "Ingestion failed")
          : undefined;
    onUpdate({ status, detail });
  }, [status, result, error, item.status, onUpdate]);
  return null;
}

const STEP: Record<UploadItem["status"], number> = { uploading: 25, queued: 45, running: 75, succeeded: 100, failed: 100 };

function UploadRow({ item }: { item: UploadItem }) {
  const Icon = item.status === "succeeded" ? CheckCircle2 : item.status === "failed" ? XCircle : Loader2;
  return (
    <li className="flex items-center gap-3 px-5 py-3">
      <Icon
        className={cn(
          "h-4 w-4 shrink-0",
          item.status === "succeeded" && "text-success",
          item.status === "failed" && "text-danger",
          !["succeeded", "failed"].includes(item.status) && "animate-spin text-primary",
        )}
        aria-hidden
      />
      <div className="min-w-0 flex-1">
        <div className="flex items-center justify-between gap-2">
          <p className="truncate text-sm font-medium">{item.name}</p>
          <span className="shrink-0 text-xs capitalize text-muted-fg">{item.detail ?? item.status}</span>
        </div>
        <div className="mt-1.5 h-1 overflow-hidden rounded-full bg-muted" role="progressbar" aria-valuenow={STEP[item.status]} aria-valuemin={0} aria-valuemax={100} aria-label={`${item.name} progress`}>
          <div
            className={cn("h-full rounded-full transition-all duration-500", item.status === "failed" ? "bg-danger" : item.status === "succeeded" ? "bg-success" : "bg-primary")}
            style={{ width: `${STEP[item.status]}%` }}
          />
        </div>
      </div>
    </li>
  );
}

export function KnowledgePage() {
  const qc = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const [uploads, setUploads] = useState<UploadItem[]>([]);
  const [selectedGroups, setSelectedGroups] = useState<string[]>(["public"]);
  const [toDelete, setToDelete] = useState<DocumentInfo | null>(null);

  const docs = useQuery({ queryKey: ["documents"], queryFn: api.listDocuments });
  const stale = useQuery({ queryKey: ["documents", "stale"], queryFn: api.staleDocuments, meta: { silent: true } });
  const groups = useQuery({ queryKey: ["groups"], queryFn: api.listGroups, meta: { silent: true }, retry: false });
  const groupNames = Array.from(new Set(["public", ...(groups.data ?? []).map((g) => g.name)]));
  const staleSet = new Set((stale.data ?? []).map((d) => d.source));

  const update = (key: string) => (patch: Partial<UploadItem>) => {
    setUploads((cur) => cur.map((u) => (u.key === key ? { ...u, ...patch } : u)));
    if (patch.status === "succeeded" || patch.status === "failed") {
      qc.invalidateQueries({ queryKey: ["documents"] });
      if (patch.status === "failed") toast.error(`Ingestion failed`, patch.detail);
    }
  };

  const uploadFiles = async (files: File[]) => {
    for (const file of files) {
      const key = `${file.name}-${file.size}-${Date.now()}`;
      setUploads((cur) => [{ key, name: file.name, size: file.size, status: "uploading" }, ...cur]);
      try {
        const res = await api.uploadDocument(file, selectedGroups);
        if (isAccepted(res)) update(key)({ status: res.status ?? "queued", jobId: res.job_id });
        else update(key)({ status: "succeeded", detail: res.skipped ? "Unchanged, skipped" : `${res.chunks} chunks indexed` });
      } catch (e) {
        toast.fromError(e, `Upload of ${file.name} failed`);
        update(key)({ status: "failed", detail: (e as Error).message });
      }
    }
  };

  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDragging(false);
    const files = Array.from(e.dataTransfer.files ?? []);
    if (files.length) void uploadFiles(files);
  };

  const del = useMutation({
    mutationFn: (source: string) => api.deleteDocument(source),
    onSuccess: (_d, source) => {
      toast.success("Source deleted", source);
      setToDelete(null);
      qc.invalidateQueries({ queryKey: ["documents"] });
    },
  });
  const reindex = useMutation({
    mutationFn: (sources?: string[]) => api.reindex(sources),
    onSuccess: (_d, sources) => {
      toast.success("Re-index started", sources?.join(", ") ?? "All sources");
      window.setTimeout(() => qc.invalidateQueries({ queryKey: ["documents"] }), 1500);
    },
  });

  const toggleGroup = (g: string) =>
    setSelectedGroups((cur) => (cur.includes(g) ? (cur.length > 1 ? cur.filter((x) => x !== g) : cur) : [...cur, g]));

  return (
    <div className="mx-auto max-w-6xl px-4 py-6 sm:px-6 lg:py-8">
      <PageHeader
        title="Knowledge base"
        description="Upload documents into access groups. Only people in a document's groups can retrieve it."
        actions={
          <Button variant="outline" onClick={() => reindex.mutate(undefined)} loading={reindex.isPending && !reindex.variables} icon={<RefreshCw className="h-4 w-4" />}>
            Re-index all
          </Button>
        }
      />

      <div className="grid gap-6 lg:grid-cols-[1fr_340px]">
        <Card>
          <div
            onDragOver={(e) => {
              e.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={onDrop}
            className={cn(
              "m-4 flex flex-col items-center justify-center rounded-xl border-2 border-dashed px-6 py-10 text-center transition",
              dragging ? "border-primary bg-primary/5" : "border-border",
            )}
          >
            <div className="rounded-2xl bg-primary/10 p-3 text-primary">
              <CloudUpload className="h-6 w-6" />
            </div>
            <p className="mt-3 text-sm font-medium">Drag and drop files here</p>
            <p className="mt-1 text-xs text-muted-fg">PDF, Markdown, text, HTML, Word, Excel, CSV, images · several at once</p>
            <Button className="mt-4" variant="outline" size="sm" onClick={() => input.current?.click()}>
              Browse files
            </Button>
            <input
              ref={input}
              type="file"
              multiple
              accept={ACCEPT}
              className="sr-only"
              aria-label="Choose files to upload"
              onChange={(e) => {
                const files = Array.from(e.target.files ?? []);
                e.target.value = "";
                if (files.length) void uploadFiles(files);
              }}
            />
          </div>
          <div className="border-t px-5 py-4">
            <p className="label">Upload into groups</p>
            <div className="flex flex-wrap gap-2">
              {groupNames.map((g) => {
                const on = selectedGroups.includes(g);
                return (
                  <button
                    key={g}
                    type="button"
                    aria-pressed={on}
                    onClick={() => toggleGroup(g)}
                    className={cn(
                      "rounded-full border px-3 py-1 text-xs font-medium transition",
                      on ? "border-primary bg-primary/10 text-primary" : "text-muted-fg hover:border-fg/30",
                    )}
                  >
                    {g}
                  </button>
                );
              })}
            </div>
          </div>
        </Card>

        <Card className="flex flex-col">
          <CardHeader title="Upload activity" description="Ingestion runs as a background job" />
          {uploads.length === 0 ? (
            <p className="px-5 py-8 text-center text-sm text-muted-fg">Nothing uploaded in this session yet.</p>
          ) : (
            <ul className="max-h-80 divide-y overflow-y-auto scrollbar-thin">
              {uploads.map((u) => (
                <Fragment key={u.key}>
                  <UploadRow item={u} />
                  {u.jobId && <JobPoller item={u} onUpdate={update(u.key)} />}
                </Fragment>
              ))}
            </ul>
          )}
        </Card>
      </div>

      <Card className="mt-6">
        <CardHeader
          title="Sources"
          description={docs.data ? `${docs.data.length} sources · ${docs.data.reduce((n, d) => n + (d.chunks ?? 0), 0)} chunks` : undefined}
        />
        {docs.isLoading ? (
          <SkeletonRows />
        ) : !docs.data?.length ? (
          <EmptyState icon={<FileText className="h-6 w-6" />} title="No documents yet" description="Upload files above, or run `docthread ingest data/sample/docs` to load the sample data." />
        ) : (
          <Table>
            <thead>
              <tr>
                <Th>Source</Th>
                <Th>Type</Th>
                <Th>Chunks</Th>
                <Th>Groups</Th>
                <Th>Last ingested</Th>
                <Th className="text-right">Actions</Th>
              </tr>
            </thead>
            <tbody>
              {docs.data.map((d) => (
                <tr key={d.source} className="hover:bg-muted/30">
                  <Td>
                    <div className="flex items-center gap-2">
                      <FileText className="h-4 w-4 shrink-0 text-muted-fg" aria-hidden />
                      <span className="max-w-[260px] truncate font-medium" title={d.source}>{d.source}</span>
                      {staleSet.has(d.source) && (
                        <Badge tone="warning" title="Older than the stale threshold; re-index or re-upload">
                          <AlertTriangle className="h-3 w-3" /> stale
                        </Badge>
                      )}
                    </div>
                  </Td>
                  <Td>
                    <Badge className="uppercase">{d.file_type || fileType(d.source) || "?"}</Badge>
                  </Td>
                  <Td className="tabular-nums">{d.chunks}</Td>
                  <Td>
                    <div className="flex flex-wrap gap-1">
                      {(d.groups ?? []).map((g) => (
                        <Badge key={g} tone={g === "public" ? "neutral" : "primary"}>{g}</Badge>
                      ))}
                    </div>
                  </Td>
                  <Td className="whitespace-nowrap text-muted-fg" >
                    <span title={formatDate(d.ingested_at)}>{relativeTime(d.ingested_at)}</span>
                  </Td>
                  <Td className="text-right">
                    <div className="flex justify-end gap-1">
                      <Button variant="ghost" size="sm" onClick={() => reindex.mutate([d.source])} aria-label={`Re-index ${d.source}`} icon={<RefreshCw className="h-3.5 w-3.5" />}>
                        <span className="hidden xl:inline">Re-index</span>
                      </Button>
                      <Button variant="ghost" size="sm" onClick={() => setToDelete(d)} aria-label={`Delete ${d.source}`} className="hover:text-danger" icon={<Trash2 className="h-3.5 w-3.5" />} />
                    </div>
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>

      <ConfirmDialog
        open={!!toDelete}
        onClose={() => setToDelete(null)}
        onConfirm={() => toDelete && del.mutate(toDelete.source)}
        loading={del.isPending}
        title={`Delete ${toDelete?.source}?`}
        description={`All ${toDelete?.chunks ?? 0} chunks are removed from the vector store and keyword index. Answers will stop citing it.`}
      />
    </div>
  );
}
