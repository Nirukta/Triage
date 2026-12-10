import { AppShell, Button, CommandPalette, ErrorState, Kbd, type PaletteCommand, Toaster } from "@triage/ui";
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
  hint: string;
  admin?: boolean;
}

const NAV: Nav[] = [
  { label: "Overview", href: "/", icon: <Gauge className="size-4" />, hint: "What is happening right now" },
  {
    label: "Incidents",
    href: "/incidents",
    icon: <Siren className="size-4" />,
    hint: "Every problem Triage has investigated",
  },
  {
    label: "Replays",
    href: "/replays",
    icon: <History className="size-4" />,
    hint: "Watch recorded investigations step by step",
  },
  {
    label: "Knowledge",
    href: "/knowledge",
    icon: <BookOpen className="size-4" />,
    hint: "Runbooks and past incidents the agents can recall",
  },
  {
    label: "Evaluation",
    href: "/eval",
    icon: <FlaskConical className="size-4" />,
    hint: "How accurate Triage is on known failures",
  },
  {
    label: "Chaos",
    href: "/chaos",
    icon: <Zap className="size-4" />,
    hint: "Break Quill on purpose to test Triage",
    admin: true,
  },
  {
    label: "Settings",
    href: "/settings",
    icon: <Settings className="size-4" />,
    hint: "Safety switch, limits and users",
    admin: true,
  },
];

const IS_MAC = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);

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
        tagline="Finds and fixes what breaks in Quill"
        pageKey={pathname}
        sidebarFooter={
          me.data?.demo_mode && !signedIn ? (
            <div className="rounded-md border border-border bg-bg p-3 text-xs text-text-muted">
              You are viewing a read-only demo.{" "}
              <a href={client.loginHref(pathname)} className="text-accent underline">
                Sign in
              </a>{" "}
              to approve fixes.
            </div>
          ) : null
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
              <span
                title="This is a public demo: visitors can look around without an account."
                className="rounded-sm border border-accent/40 bg-accent/10 px-1.5 py-px font-mono text-[11px] tracking-wider text-accent uppercase"
              >
                Demo{signedIn ? "" : ": read only"}
              </span>
            )}
            <span className="ml-auto hidden items-center gap-1 text-xs text-text-muted sm:inline-flex">
              <Kbd>{IS_MAC ? "⌘" : "Ctrl"}</Kbd>
              <Kbd>K</Kbd> search
            </span>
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
