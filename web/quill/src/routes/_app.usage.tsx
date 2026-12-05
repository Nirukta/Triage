import { EmptyState, ErrorState, formatNumber, PageHeader, Skeleton, StatCard } from "@triage/ui";
import { createFileRoute } from "@tanstack/react-router";
import { lazy, Suspense } from "react";

import { useUsage } from "../api";

// Recharts loads only on this route.
const UsageChart = lazy(() => import("../features/usage/UsageChart"));

export const Route = createFileRoute("/_app/usage")({
  component: UsagePage,
});

function UsagePage() {
  const usage = useUsage();
  return (
    <div>
      <PageHeader title="Usage" description="This month, for your account." />
      {usage.isError ? (
        <ErrorState error={usage.error} onRetry={() => void usage.refetch()} />
      ) : (
        <>
          <div className="grid gap-3 sm:grid-cols-3">
            <StatCard
              label="Questions"
              value={formatNumber(usage.data?.questions)}
              loading={usage.isPending}
            />
            <StatCard label="Tokens" value={formatNumber(usage.data?.tokens)} loading={usage.isPending} />
            <StatCard
              label="Documents"
              value={formatNumber(usage.data?.documents)}
              loading={usage.isPending}
            />
          </div>
          <div className="mt-6 rounded-lg border border-border bg-surface p-4">
            <h2 className="mb-3 text-sm font-medium">Questions by day</h2>
            {usage.isPending && <Skeleton className="h-64 w-full" />}
            {usage.data?.by_day.length === 0 && (
              <EmptyState
                title="No questions this month"
                description="Ask something in Chat to see it here."
              />
            )}
            {usage.data && usage.data.by_day.length > 0 && (
              <Suspense fallback={<Skeleton className="h-64 w-full" />}>
                <UsageChart days={usage.data.by_day} />
              </Suspense>
            )}
          </div>
        </>
      )}
    </div>
  );
}
