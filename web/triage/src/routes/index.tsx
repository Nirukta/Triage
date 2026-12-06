import {
  Badge,
  EmptyState,
  ErrorState,
  formatCost,
  formatDuration,
  formatPercent,
  LoadingRows,
  PageHeader,
  SeverityBadge,
  StatCard,
  StatusBadge,
  TimeAgo,
} from "@triage/ui";
import { createFileRoute, Link } from "@tanstack/react-router";
import { CheckCircle2, CircleSlash } from "lucide-react";

import { hasRole, useIncidents, useIntegrations, useMe, useOverview } from "../api";

export const Route = createFileRoute("/")({
  component: OverviewPage,
});

const ACTIVE = ["queued", "investigating", "awaiting_approval", "remediating", "verifying"];

function OverviewPage() {
  const overview = useOverview();
  const incidents = useIncidents({}, 15_000);
  const open = (incidents.data?.items ?? []).filter((i) => ACTIVE.includes(i.status));
  const o = overview.data;
  return (
    <div>
      <PageHeader title="Overview" description="Incidents detected and investigated in the last 7 days." />
      {overview.isError ? (
        <ErrorState error={overview.error} onRetry={() => void overview.refetch()} />
      ) : (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
          <StatCard label="Open incidents" value={o?.open_incidents ?? "-"} loading={overview.isPending} />
          <StatCard label="MTTD (7 days)" value={formatDuration(o?.mttd_s)} loading={overview.isPending} />
          <StatCard label="MTTR (7 days)" value={formatDuration(o?.mttr_s)} loading={overview.isPending} />
          <StatCard
            label="Benchmark top-1"
            value={formatPercent(o?.latest_eval?.top1 ?? null)}
            hint={
              o?.latest_eval?.run_id ? (
                <Link to="/eval" search={{ run: o.latest_eval.run_id }} className="underline">
                  latest run
                </Link>
              ) : (
                "no runs yet"
              )
            }
            loading={overview.isPending}
          />
          <StatCard
            label="Cost (7 days)"
            value={formatCost(o?.cost_usd_7d)}
            hint={o ? `${String(o.incidents_7d)} incidents` : undefined}
            loading={overview.isPending}
          />
        </div>
      )}

      <IntegrationChips />

      <h2 className="mt-8 mb-3 text-sm font-medium">Open incidents</h2>
      {incidents.isPending && <LoadingRows rows={3} />}
      {incidents.isError && <ErrorState error={incidents.error} onRetry={() => void incidents.refetch()} />}
      {incidents.isSuccess && open.length === 0 && (
        <EmptyState
          icon={<CheckCircle2 className="size-8" />}
          title="No open incidents"
          description="New alerts and anomalies open incidents here automatically."
          action={
            <Link to="/replays" className="text-sm text-accent underline">
              Watch a recorded investigation
            </Link>
          }
        />
      )}
      <ul className="space-y-2">
        {open.map((i) => (
          <li key={i.id}>
            <Link
              to="/incidents/$id"
              params={{ id: i.id }}
              className="flex flex-wrap items-center gap-3 rounded-lg border border-border bg-surface p-3 hover:border-accent"
            >
              <span className="font-mono text-xs text-text-muted">{i.human_id}</span>
              <span className="flex-1 font-medium">{i.title}</span>
              <SeverityBadge severity={i.severity} />
              <StatusBadge status={i.status} />
              <TimeAgo iso={i.opened_at} className="text-xs text-text-muted" />
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}

function IntegrationChips() {
  const me = useMe();
  const admin = hasRole(me.data, "admin");
  const integrations = useIntegrations(admin);
  if (!admin || !integrations.data) return null;
  const entries = Object.entries(integrations.data).filter(([, v]) => typeof v === "boolean");
  return (
    <div className="mt-4 flex flex-wrap gap-2" aria-label="Integrations">
      {entries.map(([name, ok]) => (
        <Badge key={name} tone={ok ? "resolved" : "neutral"}>
          {ok ? <CheckCircle2 className="size-3" /> : <CircleSlash className="size-3" />}
          {name.replace(/_/g, " ")}
        </Badge>
      ))}
    </div>
  );
}
