import type { Incident } from "@triage/api-client";
import {
  EmptyState,
  ErrorState,
  formatCost,
  formatDuration,
  formatPercent,
  GuideCard,
  LoadingRows,
  PageHeader,
  SeverityBadge,
  StatCard,
  StatusBadge,
  StepGuide,
  TimeAgo,
  Tooltip,
} from "@triage/ui";
import { createFileRoute, Link } from "@tanstack/react-router";
import {
  ArrowRight,
  BookOpen,
  CheckCircle2,
  Clock,
  DollarSign,
  FlaskConical,
  Gauge,
  History,
  Siren,
  Target,
  Timer,
} from "lucide-react";
import type { ReactNode } from "react";

import { hasRole, useIncidents, useIntegrations, useMe, useOverview } from "../api";
import { appName, useSelectedApp } from "../features/apps";
import {
  CONNECTIONS,
  connectionLabel,
  INCIDENT_STEPS,
  incidentSteps,
  STATUS_HELP,
  stepOf,
} from "../features/plain";

export const Route = createFileRoute("/")({
  component: OverviewPage,
});

const ACTIVE = ["queued", "investigating", "awaiting_approval", "remediating", "verifying"];

function OverviewPage() {
  const overview = useOverview();
  const incidents = useIncidents({}, 15_000);
  const open = (incidents.data?.items ?? []).filter((i) => ACTIVE.includes(i.status));
  const o = overview.data;
  const app = useSelectedApp();
  return (
    <div className="space-y-8">
      <PageHeader
        icon={<Gauge />}
        title="Overview"
        description="What Triage is doing right now, and how it performed over the last 7 days."
      />

      <GuideCard id="triage-how-it-works" title="How Triage works">
        <StepGuide steps={incidentSteps(app ? app.name : undefined)} />
      </GuideCard>

      {overview.isError ? (
        <ErrorState error={overview.error} onRetry={() => void overview.refetch()} />
      ) : (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
          <StatCard
            icon={<Siren />}
            label="Open incidents"
            value={o?.open_incidents ?? "-"}
            info="Problems Triage is working on right now."
            loading={overview.isPending}
          />
          <StatCard
            icon={<Clock />}
            label="Time to detect"
            value={formatDuration(o?.mttd_s)}
            info="On average, how long a problem existed before Triage opened an incident (last 7 days)."
            loading={overview.isPending}
          />
          <StatCard
            icon={<Timer />}
            label="Time to fix"
            value={formatDuration(o?.mttr_s)}
            info="On average, how long from opening an incident to a verified fix (last 7 days)."
            loading={overview.isPending}
          />
          <StatCard
            icon={<Target />}
            label="Diagnosis accuracy"
            value={formatPercent(o?.latest_eval?.top1 ?? null)}
            info="In the latest benchmark, how often Triage's first guess was the real cause."
            hint={
              o?.latest_eval?.run_id ? (
                <Link to="/eval" search={{ run: o.latest_eval.run_id }} className="underline">
                  See the benchmark
                </Link>
              ) : (
                "No benchmark yet"
              )
            }
            loading={overview.isPending}
          />
          <StatCard
            icon={<DollarSign />}
            label="AI cost (7 days)"
            value={formatCost(o?.cost_usd_7d)}
            info="What the AI calls would cost at paid list prices. The demo runs on free tiers."
            hint={o ? `${String(o.incidents_7d)} incident${o.incidents_7d === 1 ? "" : "s"}` : undefined}
            loading={overview.isPending}
          />
        </div>
      )}

      <section>
        <h2 className="mb-3 font-mono text-[11px] tracking-wider text-text-muted uppercase">
          Open incidents
        </h2>
        {incidents.isPending && <LoadingRows rows={3} />}
        {incidents.isError && <ErrorState error={incidents.error} onRetry={() => void incidents.refetch()} />}
        {incidents.isSuccess && open.length === 0 && (
          <EmptyState
            icon={<CheckCircle2 />}
            title="All quiet: nothing is broken"
            description={`When ${appName(app, "an app")} misbehaves, a new incident appears here on its own and the agents start investigating.`}
          />
        )}
        <ul className="space-y-3">
          {open.map((i) => (
            <li key={i.id}>
              <OpenIncident incident={i} />
            </li>
          ))}
        </ul>
      </section>

      <section>
        <h2 className="mb-3 font-mono text-[11px] tracking-wider text-text-muted uppercase">Explore</h2>
        <div className="grid gap-3 sm:grid-cols-3">
          <QuickLink
            to="/replays"
            icon={<History />}
            title="Watch an investigation"
            text="Replay a recorded incident step by step."
          />
          <QuickLink
            to="/knowledge"
            icon={<BookOpen />}
            title="Read the runbooks"
            text={`What the agents know about fixing ${appName(app, "your apps")}.`}
          />
          <QuickLink
            to="/eval"
            icon={<FlaskConical />}
            title="Check its accuracy"
            text="Scores on 16 known failure scenarios."
          />
        </div>
      </section>

      <Connections />
    </div>
  );
}

function OpenIncident({ incident: i }: { incident: Incident }) {
  const step = stepOf(i.status);
  return (
    <Link
      to="/incidents/$id"
      params={{ id: i.id }}
      className="group block rounded-lg border border-border bg-surface p-4 transition-colors hover:border-accent"
    >
      <div className="flex flex-wrap items-center gap-3">
        <span className="font-mono text-xs text-accent">{i.human_id}</span>
        <span className="flex-1 font-medium">{i.title}</span>
        <SeverityBadge severity={i.severity} />
        <StatusBadge status={i.status} />
        <TimeAgo iso={i.opened_at} className="text-xs text-text-muted" />
        <ArrowRight className="size-4 text-text-muted transition-transform group-hover:translate-x-0.5" />
      </div>
      <p className="mt-2 text-sm text-text-muted">
        Step {step + 1} of {INCIDENT_STEPS.length}: {STATUS_HELP[i.status] ?? ""}
        {i.top_root_cause ? ` Likely cause: ${i.top_root_cause}` : ""}
      </p>
      <div className="mt-3 flex gap-1" aria-hidden>
        {INCIDENT_STEPS.map((s, n) => (
          <span
            key={s.title}
            className={
              n < step
                ? "h-1 flex-1 bg-status-resolved"
                : n === step
                  ? "h-1 flex-1 bg-accent"
                  : "h-1 flex-1 bg-surface-2"
            }
          />
        ))}
      </div>
    </Link>
  );
}

function QuickLink({ to, icon, title, text }: { to: string; icon: ReactNode; title: string; text: string }) {
  return (
    <Link
      to={to}
      className="group flex items-start gap-3 rounded-lg border border-border bg-surface p-4 transition-colors hover:border-accent"
    >
      <span className="mt-0.5 text-text-muted transition-colors group-hover:text-accent [&_svg]:size-4">
        {icon}
      </span>
      <span>
        <span className="flex items-center gap-1 font-medium">
          {title}
          <ArrowRight className="size-3.5 text-text-muted transition-transform group-hover:translate-x-0.5" />
        </span>
        <span className="mt-0.5 block text-sm text-text-muted">{text}</span>
      </span>
    </Link>
  );
}

function Connections() {
  const me = useMe();
  const admin = hasRole(me.data, "admin");
  const integrations = useIntegrations(admin);
  if (!admin || !integrations.data) return null;
  const entries = Object.entries(integrations.data).filter(([, v]) => typeof v === "boolean");
  return (
    <section aria-label="Connections">
      <h2 className="mb-3 font-mono text-[11px] tracking-wider text-text-muted uppercase">Connections</h2>
      <div className="flex flex-wrap gap-2">
        {entries.map(([name, ok]) => (
          <Tooltip key={name} content={CONNECTIONS[name]?.help ?? name}>
            <span
              tabIndex={0}
              className="inline-flex items-center gap-2 rounded-sm border border-border bg-surface px-2 py-1 font-mono text-xs"
            >
              <span aria-hidden className={ok ? "size-1.5 bg-status-resolved" : "size-1.5 bg-text-muted"} />
              {connectionLabel(name)}
              <span className="sr-only">{ok ? "connected" : "not connected"}</span>
            </span>
          </Tooltip>
        ))}
      </div>
    </section>
  );
}
