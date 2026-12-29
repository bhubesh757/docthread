import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Monitor, Moon, Save, Sun } from "lucide-react";
import { useState } from "react";
import { Button } from "../components/ui/Button";
import { Badge, Card, CardHeader, Field, Input, PageHeader } from "../components/ui/primitives";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { LlmKeyCard } from "../components/settings/LlmKeyCard";
import { getApiBase, getGrafanaUrl, setApiBase, setGrafanaUrl, type ThemePref } from "../lib/settings";
import { useTheme } from "../lib/theme";
import { toast } from "../lib/toast";
import { cn } from "../lib/utils";

const THEMES: { id: ThemePref; label: string; icon: typeof Sun }[] = [
  { id: "light", label: "Light", icon: Sun },
  { id: "dark", label: "Dark", icon: Moon },
  { id: "system", label: "System", icon: Monitor },
];

const describe = (v: unknown): string => (v && typeof v === "object" ? Object.values(v as Record<string, unknown>).join(" / ") : String(v ?? "–"));

export function SettingsPage() {
  const qc = useQueryClient();
  const { me } = useAuth();
  const { pref, setPref } = useTheme();
  const [base, setBase] = useState(getApiBase());
  const [grafana, setGrafana] = useState(getGrafanaUrl());
  const info = useQuery({ queryKey: ["info"], queryFn: api.info });

  const save = () => {
    if (base && !/^https?:\/\//.test(base)) return toast.error("The API URL must start with http:// or https://");
    setApiBase(base);
    setGrafanaUrl(grafana);
    qc.invalidateQueries();
    toast.success("Settings saved");
  };

  return (
    <div className="mx-auto max-w-3xl px-4 py-6 sm:px-6 lg:py-8">
      <PageHeader title="Settings" description="Connection and theme are stored in this browser. The API key is stored on the server." />
      <div className="space-y-6">
        {me?.role === "owner" && <LlmKeyCard />}

        <Card>
          <CardHeader title="Connection" />
          <div className="space-y-4 p-5">
            <Field label="API base URL" htmlFor="api-base" hint="Leave empty to use the same origin (the API serves this app at /app). Example: https://docthread.example.com">
              <Input id="api-base" value={base} onChange={(e) => setBase(e.target.value)} placeholder="same origin" />
            </Field>
            <Field label="Grafana URL" htmlFor="grafana" hint="Linked from Insights. Used when the server does not advertise one.">
              <Input id="grafana" value={grafana} onChange={(e) => setGrafana(e.target.value)} placeholder="http://localhost:3000/d/docthread-overview" />
            </Field>
            <Button onClick={save} icon={<Save className="h-4 w-4" />}>Save</Button>
          </div>
        </Card>

        <Card>
          <CardHeader title="Appearance" />
          <div className="grid grid-cols-3 gap-3 p-5" role="radiogroup" aria-label="Theme">
            {THEMES.map((t) => (
              <button
                key={t.id}
                type="button"
                role="radio"
                aria-checked={pref === t.id}
                onClick={() => setPref(t.id)}
                className={cn(
                  "flex flex-col items-center gap-2 rounded-xl border p-4 text-sm font-medium transition",
                  pref === t.id ? "border-primary bg-primary/5 text-primary ring-2 ring-primary/20" : "hover:bg-muted",
                )}
              >
                <t.icon className="h-5 w-5" /> {t.label}
              </button>
            ))}
          </div>
        </Card>

        <Card>
          <CardHeader title="Server" description="From GET /v1/info" />
          <dl className="grid grid-cols-1 gap-x-6 gap-y-3 p-5 text-sm sm:grid-cols-2">
            {info.data ? (
              <>
                <div><dt className="label">Version</dt><dd>{info.data.name} {info.data.version}</dd></div>
                <div><dt className="label">Mode</dt><dd><Badge tone={info.data.mode === "mock" ? "warning" : "success"}>{info.data.mode}</Badge></dd></div>
                <div><dt className="label">LLM</dt><dd className="break-words">{describe(info.data.llm)}</dd></div>
                <div><dt className="label">Embedder</dt><dd className="break-words">{describe(info.data.embedder)}</dd></div>
                <div><dt className="label">Vector store</dt><dd>{describe(info.data.vector_store)}</dd></div>
                <div>
                  <dt className="label">Features</dt>
                  <dd className="flex flex-wrap gap-1">
                    {(Array.isArray(info.data.features) ? info.data.features : Object.keys(info.data.features ?? {}).filter((k) => (info.data.features as Record<string, unknown>)[k])).map((f) => (
                      <Badge key={f} tone="primary">{f}</Badge>
                    ))}
                  </dd>
                </div>
              </>
            ) : (
              <p className="text-muted-fg">{info.isLoading ? "Loading..." : "Server not reachable"}</p>
            )}
          </dl>
        </Card>
      </div>
    </div>
  );
}
