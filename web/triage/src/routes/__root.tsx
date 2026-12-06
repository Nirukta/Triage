import { AppShell, Button, CommandPalette, ErrorState, type PaletteCommand, Toaster } from "@triage/ui";
import type { QueryClient } from "@tanstack/react-query";
import { createRootRouteWithContext, Link, Outlet, useLocation, useNavigate } from "@tanstack/react-router";
import { BookOpen, Bug, FlaskConical, Gauge, History, Settings, Siren, Zap } from "lucide-react";
import type { ReactNode } from "react";

import { API, client, hasRole, queryClient, useMe } from "../api";

export const Route = createRootRouteWithContext<{ queryClient: QueryClient }>()({
  component: Root,
  errorComponent: ({ error, reset }) => (
    <div className="p-8">
      <ErrorState error={error} onRetry={reset} />
    </div>
  ),
  notFoundComponent: () => <ErrorState title="Page not found" />,
});

interface Nav {
  label: string;
  href: string;
  icon: ReactNode;
  admin?: boolean;
}

const NAV: Nav[] = [
  { label: "Overview", href: "/", icon: <Gauge className="size-4" /> },
  { label: "Incidents", href: "/incidents", icon: <Siren className="size-4" /> },
  { label: "Replays", href: "/replays", icon: <History className="size-4" /> },
  { label: "Knowledge", href: "/knowledge", icon: <BookOpen className="size-4" /> },
  { label: "Evaluation", href: "/eval", icon: <FlaskConical className="size-4" /> },
  { label: "Chaos", href: "/chaos", icon: <Zap className="size-4" />, admin: true },
  { label: "Settings", href: "/settings", icon: <Settings className="size-4" />, admin: true },
];

async function logout() {
  await client.request(`${API}/auth/logout`, { method: "POST" });
  queryClient.clear();
  window.location.assign("/");
}

function Root() {
  const me = useMe();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const isAdmin = hasRole(me.data, "admin");
  const nav = NAV.filter((n) => !n.admin || isAdmin).map((n) => ({
    ...n,
    active: n.href === "/" ? pathname === "/" : pathname.startsWith(n.href),
  }));
  const commands: PaletteCommand[] = nav.map((n) => ({
    id: n.href,
    label: n.label,
    run: () => void navigate({ to: n.href }),
  }));
  const signedIn = Boolean(me.data?.id);
  return (
    <>
      <AppShell
        brand={
          <span className="inline-flex items-center gap-2">
            <Bug className="size-4 text-accent" /> Triage
          </span>
        }
        nav={nav}
        renderLink={(item, className) => (
          <Link to={item.href} className={className}>
            {item.icon}
            {item.label}
          </Link>
        )}
        user={signedIn ? { login: me.data?.github_login ?? null, role: me.data?.role ?? null } : null}
        userMenu={[{ label: "Sign out", onSelect: () => void logout() }]}
        topBar={
          <>
            {me.data?.demo_mode && (
              <span className="rounded-full border border-chart-6 px-2 py-0.5 text-xs text-chart-6">
                Demo{signedIn ? "" : ": read only"}
              </span>
            )}
            <span className="ml-auto hidden text-xs text-text-muted sm:inline">⌘K to jump</span>
            {!signedIn && !me.isPending && (
              <Button asChild size="sm" variant="outline">
                <a href={client.loginHref(pathname)}>Sign in</a>
              </Button>
            )}
          </>
        }
      >
        <Outlet />
      </AppShell>
      <CommandPalette commands={commands} />
      <Toaster />
    </>
  );
}
