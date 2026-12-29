import { useQuery } from "@tanstack/react-query";
import { Activity, Coins, Database, ExternalLink, Gauge, MessageSquareText, ShieldAlert, ThumbsUp } from "lucide-react";
import type { ReactNode } from "react";
import { Area, AreaChart, Bar, BarChart, CartesianGrid, Tooltip, XAxis, YAxis } from "recharts";
import { ResponsiveContainer } from "recharts";
import { Card, CardHeader, EmptyState, PageHeader, Skeleton } from "../components/ui/primitives";
import { api } from "../lib/api";
import { getGrafanaUrl } from "../lib/settings";
import { formatCurrency, formatNumber, formatPercent } from "../lib/utils";

function Kpi({ label, value, hint, icon }: { label: string; value: ReactNode; hint?: ReactNode; icon: ReactNode }) {
  return (
    <Card className="p-4">
      <div className="flex items-center justify-between">
        <p className="text-xs font-medium uppercase tracking-wide text-muted-fg">{label}</p>
        <span className="rounded-lg bg-primary/10 p-1.5 text-primary">{icon}</span>
      </div>
      <p className="mt-3 text-2xl font-semibold tabular-nums tracking-tight">{value}</p>
      {hint && <p className="mt-1 text-xs text-muted-fg">{hint}</p>}
    </Card>
  );
}

const axis = { stroke: "var(--chart-text)", fontSize: 11, tickLine: false, axisLine: false } as const;
const tooltipStyle = {
  contentStyle: { background: "hsl(var(--card))", border: "1px solid hsl(var(--border))", borderRadius: 10, fontSize: 12 },
  labelStyle: { color: "hsl(var(--fg))", fontWeight: 600 },
  itemStyle: { color: "hsl(var(--fg))" },
};

function ChartCard({ title, description, children }: { title: string; description?: string; children: ReactNode }) {
  return (
    <Card>
      <CardHeader title={title} description={description} />
      <div className="h-64 p-4">{children}</div>
    </Card>
  );
}

export function InsightsPage() {
  const stats = useQuery({ queryKey: ["stats"], queryFn: api.stats, refetchInterval: 30_000 });
  const info = useQuery({ queryKey: ["info"], queryFn: api.info, meta: { silent: true } });
  const grafana = info.data?.grafana_url || getGrafanaUrl();
  const s = stats.data;
  const fb = s?.feedback ?? { up: 0, down: 0 };
  const fbTotal = fb.up + fb.down;
  const days = (s?.by_day ?? []).map((d) => ({ ...d, label: String(d.day).slice(5) }));

  return (
    <div className="mx-auto max-w-6xl px-4 py-6 sm:px-6 lg:py-8">
      <PageHeader
        title="Insights"
        description="Live usage for this tenant over the last 24 hours. Detailed dashboards and alerts live in Grafana."
        actions={
          grafana ? (
            <a href={grafana} target="_blank" rel="noreferrer noopener" className="inline-flex h-10 items-center gap-2 rounded-lg border bg-card px-4 text-sm font-medium shadow-sm hover:bg-muted">
              Open Grafana <ExternalLink className="h-4 w-4" />
            </a>
          ) : (
            <span className="text-xs text-muted-fg">Set a Grafana URL in Settings to link dashboards</span>
          )
        }
      />

      <div className="grid grid-cols-1 gap-4 min-[420px]:grid-cols-2 lg:grid-cols-4">
        {stats.isLoading
          ? Array.from({ length: 8 }, (_, i) => <Skeleton key={i} className="h-[110px] rounded-xl" />)
          : s && (
              <>
                <Kpi label="Requests (24h)" value={formatNumber(s.requests_24h)} icon={<Activity className="h-4 w-4" />} />
                <Kpi label="Tokens (24h)" value={formatNumber(s.tokens_24h)} icon={<MessageSquareText className="h-4 w-4" />} />
                <Kpi label="Cost (24h)" value={formatCurrency(s.cost_24h)} icon={<Coins className="h-4 w-4" />} hint="Model spend, estimated" />
                <Kpi label="Cache hit rate" value={formatPercent(s.cache_hit_rate)} icon={<Gauge className="h-4 w-4" />} hint="Answers served from the semantic cache" />
                <Kpi label="Guardrail blocks" value={formatNumber(s.guard_blocks_24h)} icon={<ShieldAlert className="h-4 w-4" />} hint="Injection, policy or PII" />
                <Kpi
                  label="Feedback"
                  value={fbTotal ? formatPercent(fb.up / fbTotal) : "–"}
                  icon={<ThumbsUp className="h-4 w-4" />}
                  hint={`${fb.up} up · ${fb.down} down`}
                />
                <Kpi label="Documents" value={formatNumber(s.documents)} icon={<Database className="h-4 w-4" />} hint={`${formatNumber(s.chunks)} chunks`} />
                <Kpi label="Sessions" value={formatNumber(s.sessions)} icon={<MessageSquareText className="h-4 w-4" />} />
              </>
            )}
      </div>

      {s && days.length === 0 && (
        <Card className="mt-6">
          <EmptyState title="No daily history yet" description="Charts appear once the API has recorded requests." />
        </Card>
      )}
      {days.length > 0 && (
        <div className="mt-6 grid gap-6 lg:grid-cols-2">
          <ChartCard title="Requests per day">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={days} margin={{ top: 8, right: 8, bottom: 0, left: -12 }}>
                <defs>
                  <linearGradient id="reqFill" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor="var(--series-1)" stopOpacity={0.25} />
                    <stop offset="100%" stopColor="var(--series-1)" stopOpacity={0} />
                  </linearGradient>
                </defs>
                <CartesianGrid stroke="var(--chart-grid)" vertical={false} />
                <XAxis dataKey="label" {...axis} />
                <YAxis {...axis} allowDecimals={false} />
                <Tooltip {...tooltipStyle} cursor={{ stroke: "var(--chart-text)", strokeDasharray: "3 3" }} />
                <Area type="monotone" dataKey="requests" name="Requests" stroke="var(--series-1)" strokeWidth={2} fill="url(#reqFill)" activeDot={{ r: 4 }} />
              </AreaChart>
            </ResponsiveContainer>
          </ChartCard>
          <ChartCard title="Tokens per day">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={days} margin={{ top: 8, right: 8, bottom: 0, left: -6 }}>
                <CartesianGrid stroke="var(--chart-grid)" vertical={false} />
                <XAxis dataKey="label" {...axis} />
                <YAxis {...axis} tickFormatter={(v: number) => formatNumber(v)} />
                <Tooltip {...tooltipStyle} cursor={{ fill: "hsl(var(--muted))" }} formatter={(v: number) => formatNumber(v)} />
                <Bar dataKey="tokens" name="Tokens" fill="var(--series-1)" radius={[4, 4, 0, 0]} maxBarSize={28} />
              </BarChart>
            </ResponsiveContainer>
          </ChartCard>
          <ChartCard title="Cost per day (USD)">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={days} margin={{ top: 8, right: 8, bottom: 0, left: -6 }}>
                <CartesianGrid stroke="var(--chart-grid)" vertical={false} />
                <XAxis dataKey="label" {...axis} />
                <YAxis {...axis} tickFormatter={(v: number) => `$${v}`} />
                <Tooltip {...tooltipStyle} cursor={{ fill: "hsl(var(--muted))" }} formatter={(v: number) => formatCurrency(v)} />
                <Bar dataKey="cost" name="Cost" fill="var(--series-1)" radius={[4, 4, 0, 0]} maxBarSize={28} />
              </BarChart>
            </ResponsiveContainer>
          </ChartCard>
          <ChartCard title="Answer feedback" description="Thumbs up and down from the chat">
            <div className="flex h-full flex-col justify-center gap-5 px-2">
              {(["up", "down"] as const).map((k) => {
                const n = fb[k];
                const pct = fbTotal ? n / fbTotal : 0;
                return (
                  <div key={k}>
                    <div className="mb-1.5 flex justify-between text-sm">
                      <span className="font-medium">{k === "up" ? "Helpful" : "Not helpful"}</span>
                      <span className="tabular-nums text-muted-fg">{n} · {formatPercent(pct)}</span>
                    </div>
                    <div className="h-3 overflow-hidden rounded-full bg-muted" role="img" aria-label={`${k}: ${n} (${formatPercent(pct)})`}>
                      <div className="h-full rounded-full" style={{ width: `${pct * 100}%`, background: k === "up" ? "var(--series-1)" : "var(--series-2)" }} />
                    </div>
                  </div>
                );
              })}
            </div>
          </ChartCard>
        </div>
      )}
    </div>
  );
}
