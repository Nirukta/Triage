import {
  EmptyState,
  ErrorState,
  formatDuration,
  LoadingRows,
  PageHeader,
  SeverityBadge,
  StatusBadge,
} from "@triage/ui";
import { createFileRoute, Link } from "@tanstack/react-router";
import { History, PlayCircle } from "lucide-react";

import { useReplays } from "../api";

export const Route = createFileRoute("/replays")({
  component: ReplaysPage,
});

function ReplaysPage() {
  const replays = useReplays();
  return (
    <div>
      <PageHeader
        icon={<History />}
        title="Replays"
        description="Recorded investigations you can watch step by step, from the first alert to the fix."
      />
      {replays.isPending && <LoadingRows rows={4} />}
      {replays.isError && <ErrorState error={replays.error} onRetry={() => void replays.refetch()} />}
      {replays.data?.items.length === 0 && (
        <EmptyState
          icon={<History className="size-8" />}
          title="No recorded investigations yet"
          description="Recorded investigations let you watch Triage work through a real incident, step by step. They appear here once some are saved."
        />
      )}
      <ul className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {replays.data?.items.map((i) => (
          <li key={i.id} className="flex flex-col rounded-lg border border-border bg-surface p-4">
            <div className="flex items-start justify-between gap-2">
              <h2 className="font-medium">{i.title}</h2>
              <SeverityBadge severity={i.severity} />
            </div>
            <p className="mt-1 line-clamp-3 text-sm text-text-muted">
              {i.top_root_cause ?? "No root cause recorded"}
            </p>
            <div className="mt-3 flex flex-wrap items-center gap-2 text-xs text-text-muted">
              <StatusBadge status={i.status} />
              {i.service && <span>{i.service}</span>}
              {i.ttd_s !== null && <span>TTD {formatDuration(i.ttd_s)}</span>}
              <span>{i.agent_mode}</span>
            </div>
            <Link
              to="/incidents/$id"
              params={{ id: i.id }}
              search={{ replay: true }}
              className="mt-4 inline-flex items-center gap-1 self-start text-sm font-medium text-accent hover:underline"
            >
              <PlayCircle className="size-4" /> Play investigation
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}
