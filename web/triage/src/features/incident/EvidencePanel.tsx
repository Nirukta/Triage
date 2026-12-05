/** Right column: the selected evidence, rendered by source. */
import type { EvidenceItem, IncidentDetail } from "@triage/api-client";
import {
  Badge,
  CodeDiff,
  EmptyState,
  ErrorState,
  JsonViewer,
  LoadingRows,
  Skeleton,
  Table,
  TD,
  TH,
  THead,
  TR,
} from "@triage/ui";
import { ExternalLink, FileSearch, ShieldAlert } from "lucide-react";
import { lazy, Suspense } from "react";

import { useEvidence } from "../../api";
import { type EvidenceView, evidenceView } from "./evidence";
import type { Marker } from "./MetricChart";

const MetricChart = lazy(() => import("./MetricChart"));

export function EvidencePanel({
  evidenceId,
  incident,
}: {
  evidenceId: string | null;
  incident: IncidentDetail | null;
}) {
  const ev = useEvidence(evidenceId);
  if (!evidenceId) {
    return (
      <EmptyState
        icon={<FileSearch className="size-8" />}
        title="No evidence selected"
        description="Pick an evidence chip on a hypothesis to see what the agents found."
      />
    );
  }
  if (ev.isPending) return <LoadingRows rows={4} />;
  if (ev.isError) return <ErrorState error={ev.error} onRetry={() => void ev.refetch()} />;
  return <EvidenceDetail item={ev.data} incident={incident} />;
}

function markersFor(incident: IncidentDetail | null): Marker[] {
  if (!incident) return [];
  const out: Marker[] = [];
  for (const a of incident.alerts) if (a.starts_at) out.push({ t: Date.parse(a.starts_at), label: a.name });
  for (const e of incident.evidence) {
    if ((e.source === "git" || e.source === "config") && e.window?.[1])
      out.push({ t: Date.parse(e.window[1]), label: e.source === "git" ? "deploy" : "config" });
  }
  return out;
}

export function EvidenceDetail({ item, incident }: { item: EvidenceItem; incident: IncidentDetail | null }) {
  const view = evidenceView(item);
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone="accent">{item.source}</Badge>
        <code className="text-xs text-text-muted">{item.tool}</code>
        {item.suspicious && (
          <Badge tone="warning">
            <ShieldAlert className="size-3" /> suspicious content
          </Badge>
        )}
      </div>
      <p className="text-sm">{item.finding}</p>
      <EvidenceBody view={view} incident={incident} />
      {item.link && (
        <a
          href={item.link}
          target="_blank"
          rel="noreferrer noopener"
          className="inline-flex items-center gap-1 text-sm text-accent underline"
        >
          Open in Grafana <ExternalLink className="size-3.5" />
        </a>
      )}
    </div>
  );
}

export function EvidenceBody({ view, incident }: { view: EvidenceView; incident: IncidentDetail | null }) {
  switch (view.kind) {
    case "metrics":
      return (
        <div className="space-y-4">
          {view.series.slice(0, 4).map((s) => (
            <figure key={s.label}>
              <figcaption className="mb-1 flex justify-between gap-2 text-xs text-text-muted">
                <span className="truncate">{s.label}</span>
                {s.changeRatio !== null && (
                  <span className="tabular-nums">x{s.changeRatio.toFixed(2)} vs baseline</span>
                )}
              </figcaption>
              <Suspense fallback={<Skeleton className="h-44 w-full" />}>
                <MetricChart
                  series={s}
                  shadeFrom={incident ? Date.parse(incident.opened_at) : null}
                  markers={markersFor(incident)}
                />
              </Suspense>
            </figure>
          ))}
        </div>
      );
    case "logs":
      return (
        <Table>
          <THead>
            <tr>
              <TH>Template</TH>
              <TH className="text-right">Count</TH>
            </tr>
          </THead>
          <tbody>
            {view.templates.map((t, i) => (
              <TR key={i}>
                <TD className="font-mono text-xs break-all">
                  {t.isNew && (
                    <Badge tone="critical" className="mr-1">
                      NEW
                    </Badge>
                  )}
                  {t.level !== "info" && (
                    <Badge tone={t.level === "error" ? "critical" : "warning"} className="mr-1">
                      {t.level}
                    </Badge>
                  )}
                  {t.template}
                </TD>
                <TD className="text-right tabular-nums">{t.count}</TD>
              </TR>
            ))}
          </tbody>
        </Table>
      );
    case "traces":
      return (
        <div className="space-y-1" aria-label="Critical path waterfall">
          <p className="text-xs text-text-muted">
            Critical path, {view.totalMs.toFixed(0)} ms
            {view.errors ? `, ${String(view.errors)} error spans` : ""}
          </p>
          {view.spans.map((s, i) => {
            const left = view.totalMs ? (s.offsetMs / view.totalMs) * 100 : 0;
            const width = view.totalMs ? Math.max(1, (s.durationMs / view.totalMs) * 100) : 100;
            return (
              <div key={i} className="text-xs">
                <div className="flex justify-between gap-2">
                  <span className="truncate">
                    {s.service && <span className="text-text-muted">{s.service} · </span>}
                    {s.name}
                  </span>
                  <span className="tabular-nums text-text-muted">{s.durationMs.toFixed(0)} ms</span>
                </div>
                <div className="relative h-2 rounded bg-surface-2">
                  <div
                    className={
                      s.error ? "absolute h-2 rounded bg-sev-critical" : "absolute h-2 rounded bg-chart-2"
                    }
                    style={{ left: `${String(left)}%`, width: `${String(Math.min(width, 100 - left))}%` }}
                  />
                </div>
              </div>
            );
          })}
        </div>
      );
    case "diff":
      return (
        <div className="space-y-1">
          {view.title && <p className="text-xs text-text-muted">{view.title}</p>}
          <CodeDiff diff={view.diff} />
        </div>
      );
    case "table":
      return (
        <Table>
          <tbody>
            {view.rows.map(([k, v]) => (
              <TR key={k}>
                <TD className="font-mono text-xs">{k}</TD>
                <TD className="tabular-nums">{v}</TD>
              </TR>
            ))}
          </tbody>
        </Table>
      );
    case "json":
      return <JsonViewer value={view.value} />;
  }
}
