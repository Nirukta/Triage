import { ErrorState, Toaster } from "@triage/ui";
import type { QueryClient } from "@tanstack/react-query";
import { createRootRouteWithContext, Outlet } from "@tanstack/react-router";

export const Route = createRootRouteWithContext<{ queryClient: QueryClient }>()({
  component: () => (
    <div className="min-h-screen bg-bg text-text">
      <Outlet />
      <Toaster />
    </div>
  ),
  errorComponent: ({ error, reset }) => (
    <div className="p-8">
      <ErrorState error={error} onRetry={reset} />
    </div>
  ),
  notFoundComponent: () => (
    <div className="p-8">
      <ErrorState title="Page not found" />
    </div>
  ),
});
