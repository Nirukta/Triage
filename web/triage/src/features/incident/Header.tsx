import type { IncidentDetail } from "@triage/api-client";
import { cn, formatCost, formatDuration, formatNumber, SeverityBadge, Timer } from "@triage/ui";
import { Check } from "lucide-react";

import { STEPPER, stepperIndex } from "./reducer";

export function StatusStepper({ status }: { status: string | null }) {
  const current = stepperIndex(status);
  const done = status === "resolved" || status === "inconclusive" || status === "closed";
  return (
    <ol className="flex flex-wrap items-center gap-1 text-xs" aria-label="Investigation progress">
      {STEPPER.map((s, i) => {
        const label = i === STEPPER.length - 1 && status === "inconclusive" ? "Inconclusive" : s.label;
        const state = i < current || (done && i === current) ? "done" : i === current ? "current" : "todo";
        return (
          <li
            key={s.key}
            className="flex items-center gap-1"
            aria-current={state === "current" ? "step" : undefined}
          >
            <span
              className={cn(
                "inline-flex items-center gap-1 rounded-full border px-2 py-0.5",
                state === "done" && "border-status-resolved text-status-resolved",
                state === "current" && "border-accent bg-accent/10 font-medium text-accent",
                state === "todo" && "border-border text-text-muted",
              )}
            >
              {state === "done" && <Check className="size-3" />}
              {label}
            </span>
            {i < STEPPER.length - 1 && (
              <span className="text-text-muted" aria-hidden>
                →
              </span>
            )}
          </li>
        );
      })}
    </ol>
  );
}

export function IncidentHeader({
  incident,
  status,
  tokens,
  replay,
}: {
  incident: IncidentDetail;
  status: string | null;
  tokens: number;
  replay?: boolean;
}) {
  return (
    <header className="mb-4 space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-sm text-text-muted">{incident.human_id}</span>
        <h1 className="text-lg font-semibold">{incident.title}</h1>
        <SeverityBadge severity={incident.severity} />
        {replay && (
          <span className="rounded-full border border-chart-6 px-2 py-0.5 text-xs text-chart-6">replay</span>
        )}
      </div>
      <StatusStepper status={status} />
      <dl className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-text-muted">
        <div>
          <dt className="inline">Open for </dt>
          <dd className="inline text-text">
            <Timer
              since={incident.opened_at}
              until={incident.resolved_at ?? (replay ? incident.opened_at : null)}
            />
          </dd>
        </div>
        {incident.ttd_s !== null && (
          <div>
            <dt className="inline">TTD </dt>
            <dd className="inline text-text tabular-nums">{formatDuration(incident.ttd_s)}</dd>
          </div>
        )}
        <div>
          <dt className="inline">Tokens </dt>
          <dd className="inline text-text tabular-nums">{formatNumber(tokens)}</dd>
        </div>
        <div>
          <dt className="inline">Cost </dt>
          <dd className="inline text-text tabular-nums">{formatCost(incident.cost_usd)}</dd>
        </div>
        {incident.service && (
          <div>
            <dt className="inline">Service </dt>
            <dd className="inline text-text">{incident.service}</dd>
          </div>
        )}
      </dl>
    </header>
  );
}
