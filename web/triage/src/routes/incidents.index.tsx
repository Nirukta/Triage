import {
  Button,
  EmptyState,
  ErrorState,
  formatCost,
  formatDuration,
  Input,
  LoadingRows,
  PageHeader,
  Select,
  SeverityBadge,
  StatusBadge,
  statusLabel,
  Table,
  TD,
  TH,
  THead,
  TimeAgo,
  TR,
} from "@triage/ui";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { Siren, X } from "lucide-react";

import { type IncidentFilters, useIncidents } from "../api";
import { appName, useSelectedApp } from "../features/apps";

const STATUSES = [
  "queued",
  "investigating",
  "awaiting_approval",
  "remediating",
  "verifying",
  "resolved",
  "inconclusive",
  "closed",
];
const SEVERITIES = ["critical", "warning", "info"];

export const Route = createFileRoute("/incidents/")({
  validateSearch: (s: Record<string, unknown>): IncidentFilters & { prev?: string } => {
    const pick = (k: string) => {
      const v = s[k];
      return typeof v === "string" && v ? v : undefined;
    };
    return {
      status: pick("status"),
      severity: pick("severity"),
      service: pick("service"),
      from: pick("from"),
      to: pick("to"),
      cursor: pick("cursor"),
      prev: pick("prev"),
    };
  },
  component: IncidentsPage,
});

function IncidentsPage() {
  const { prev, ...filters } = Route.useSearch();
  const navigate = useNavigate({ from: "/incidents/" });
  const incidents = useIncidents(filters);
  const app = useSelectedApp();
  const navigateTo = useNavigate();
  const filtered = Boolean(
    filters.status || filters.severity || filters.service || filters.from || filters.to,
  );
  // Changing a filter starts again from the first page.
  const setFilter = (key: keyof IncidentFilters, value: string) =>
    void navigate({
      search: (s) => ({ ...s, [key]: value || undefined, cursor: undefined, prev: undefined }),
    });

  return (
    <div>
      <PageHeader
        icon={<Siren />}
        title="Incidents"
        description="Every problem Triage has opened, newest first. Click one to see the evidence, the suggested fix and what happened."
      />
      <div className="mb-4 flex flex-wrap gap-2">
        <Select
          aria-label="Status"
          className="w-44"
          placeholder="Any status"
          value={filters.status ?? ""}
          options={STATUSES.map((v) => ({ value: v, label: statusLabel(v) }))}
          onChange={(e) => {
            setFilter("status", e.target.value);
          }}
        />
        <Select
          aria-label="Severity"
          className="w-36"
          placeholder="Any severity"
          value={filters.severity ?? ""}
          options={SEVERITIES.map((v) => ({ value: v, label: v.charAt(0).toUpperCase() + v.slice(1) }))}
          onChange={(e) => {
            setFilter("severity", e.target.value);
          }}
        />
        <Input
          aria-label="Service"
          className="w-40"
          placeholder="Service"
          defaultValue={filters.service ?? ""}
          onBlur={(e) => {
            setFilter("service", e.target.value.trim());
          }}
        />
        <label className="flex items-center gap-1 text-xs text-text-muted">
          From
          <Input
            type="date"
            className="w-40"
            value={filters.from?.slice(0, 10) ?? ""}
            onChange={(e) => {
              setFilter("from", e.target.value ? `${e.target.value}T00:00:00Z` : "");
            }}
          />
        </label>
        <label className="flex items-center gap-1 text-xs text-text-muted">
          To
          <Input
            type="date"
            className="w-40"
            value={filters.to?.slice(0, 10) ?? ""}
            onChange={(e) => {
              setFilter("to", e.target.value ? `${e.target.value}T23:59:59Z` : "");
            }}
          />
        </label>
        {filtered && (
          <Button variant="ghost" size="sm" onClick={() => void navigate({ search: {} })}>
            <X className="size-4" /> Clear filters
          </Button>
        )}
      </div>
      {incidents.isPending && <LoadingRows rows={8} />}
      {incidents.isError && <ErrorState error={incidents.error} onRetry={() => void incidents.refetch()} />}
      {incidents.data?.items.length === 0 && (
        <EmptyState
          icon={<Siren className="size-8" />}
          title={filtered ? "No incidents match these filters" : "No incidents yet"}
          description={
            filtered
              ? "Try fewer filters."
              : `Incidents appear here when ${appName(app, "an app")} has a problem. Meanwhile, watch a recorded one in Replays.`
          }
          action={
            filtered ? (
              <Button variant="outline" onClick={() => void navigate({ search: {} })}>
                Clear filters
              </Button>
            ) : undefined
          }
        />
      )}
      {incidents.data && incidents.data.items.length > 0 && (
        <>
          <Table>
            <THead>
              <tr>
                <TH>ID</TH>
                <TH>What happened</TH>
                <TH>Severity</TH>
                <TH>Status</TH>
                <TH>Service</TH>
                <TH>Likely cause</TH>
                <TH className="text-right" title="Time from opening the incident to the first diagnosis">
                  Time to diagnose
                </TH>
                <TH className="text-right" title="AI cost at paid list prices">
                  AI cost
                </TH>
                <TH>Opened</TH>
              </tr>
            </THead>
            <tbody>
              {incidents.data.items.map((i) => (
                <TR
                  key={i.id}
                  className="cursor-pointer transition-colors hover:bg-surface"
                  onClick={(e) => {
                    if ((e.target as HTMLElement).closest("a")) return;
                    void navigateTo({ to: "/incidents/$id", params: { id: i.id } });
                  }}
                >
                  <TD className="font-mono text-xs">
                    <Link to="/incidents/$id" params={{ id: i.id }} className="text-accent hover:underline">
                      {i.human_id}
                    </Link>
                  </TD>
                  <TD className="max-w-xs">
                    <Link to="/incidents/$id" params={{ id: i.id }} className="line-clamp-2 hover:underline">
                      {i.title}
                    </Link>
                  </TD>
                  <TD>
                    <SeverityBadge severity={i.severity} />
                  </TD>
                  <TD>
                    <StatusBadge status={i.status} />
                  </TD>
                  <TD className="text-text-muted">{i.service ?? "-"}</TD>
                  <TD className="max-w-xs text-xs text-text-muted">
                    <span className="line-clamp-2">{i.top_root_cause ?? "-"}</span>
                  </TD>
                  <TD className="text-right tabular-nums">{formatDuration(i.ttd_s)}</TD>
                  <TD className="text-right tabular-nums">{formatCost(i.cost_usd)}</TD>
                  <TD className="text-xs text-text-muted">
                    <TimeAgo iso={i.opened_at} />
                  </TD>
                </TR>
              ))}
            </tbody>
          </Table>
          <nav className="mt-3 flex justify-end gap-2" aria-label="Pagination">
            <Button
              variant="outline"
              size="sm"
              disabled={!filters.cursor}
              onClick={() => void navigate({ search: (s) => ({ ...s, cursor: prev, prev: undefined }) })}
            >
              {prev ? "Previous" : "First page"}
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={!incidents.data.next_cursor}
              onClick={() =>
                void navigate({
                  search: (s) => ({
                    ...s,
                    prev: filters.cursor,
                    cursor: incidents.data.next_cursor ?? undefined,
                  }),
                })
              }
            >
              Next
            </Button>
          </nav>
        </>
      )}
    </div>
  );
}
