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
  Table,
  TD,
  TH,
  THead,
  TimeAgo,
  TR,
} from "@triage/ui";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { Siren } from "lucide-react";

import { type IncidentFilters, useIncidents } from "../api";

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
  // Changing a filter starts again from the first page.
  const setFilter = (key: keyof IncidentFilters, value: string) =>
    void navigate({
      search: (s) => ({ ...s, [key]: value || undefined, cursor: undefined, prev: undefined }),
    });

  return (
    <div>
      <PageHeader title="Incidents" description="Every incident Triage opened, newest first." />
      <div className="mb-4 flex flex-wrap gap-2">
        <Select
          aria-label="Status"
          className="w-44"
          placeholder="Any status"
          value={filters.status ?? ""}
          options={STATUSES.map((v) => ({ value: v, label: v.replace(/_/g, " ") }))}
          onChange={(e) => {
            setFilter("status", e.target.value);
          }}
        />
        <Select
          aria-label="Severity"
          className="w-36"
          placeholder="Any severity"
          value={filters.severity ?? ""}
          options={SEVERITIES.map((v) => ({ value: v, label: v }))}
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
      </div>
      {incidents.isPending && <LoadingRows rows={8} />}
      {incidents.isError && <ErrorState error={incidents.error} onRetry={() => void incidents.refetch()} />}
      {incidents.data?.items.length === 0 && (
        <EmptyState
          icon={<Siren className="size-8" />}
          title="No incidents match"
          description="Clear the filters, or open a recorded investigation."
          action={
            <Button variant="outline" onClick={() => void navigate({ search: {} })}>
              Clear filters
            </Button>
          }
        />
      )}
      {incidents.data && incidents.data.items.length > 0 && (
        <>
          <Table>
            <THead>
              <tr>
                <TH>ID</TH>
                <TH>Title</TH>
                <TH>Severity</TH>
                <TH>Status</TH>
                <TH>Service</TH>
                <TH>Top root cause</TH>
                <TH className="text-right">TTD</TH>
                <TH className="text-right">Cost</TH>
                <TH>Opened</TH>
              </tr>
            </THead>
            <tbody>
              {incidents.data.items.map((i) => (
                <TR key={i.id} className="hover:bg-surface">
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
