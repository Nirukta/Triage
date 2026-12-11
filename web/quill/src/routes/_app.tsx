/** Signed-in layout: app shell, nav and the sign-in guard. */
import { AppShell, Button, EmptyState, LoadingRows } from "@triage/ui";
import { createFileRoute, Link, Outlet, useLocation } from "@tanstack/react-router";
import { BarChart3, Feather, Library, LogIn, MessagesSquare } from "lucide-react";

import { API, client, queryClient, useMe } from "../api";

export const Route = createFileRoute("/_app")({
  component: AppLayout,
});

async function logout() {
  await client.request(`${API}/auth/logout`, { method: "POST" });
  queryClient.clear();
  window.location.assign("/quill/");
}

function AppLayout() {
  const me = useMe();
  const { pathname } = useLocation();
  if (me.isPending) {
    return (
      <div className="p-8">
        <LoadingRows rows={4} />
      </div>
    );
  }
  if (!me.data?.id) {
    return (
      <div className="mx-auto max-w-md p-12">
        <EmptyState
          icon={<LogIn className="size-8" />}
          title="Sign in to use Quill"
          description="Sign in with your GitHub account. Your documents and conversations stay private to you."
          action={
            <Button asChild>
              <a href={`${API}/auth/login?next=${encodeURIComponent(`/quill${pathname}`)}`}>
                Sign in with GitHub
              </a>
            </Button>
          }
        />
      </div>
    );
  }
  const nav = [
    {
      label: "Library",
      href: "/library",
      icon: <Library className="size-4" />,
      hint: "Upload and manage your documents",
    },
    {
      label: "Chat",
      href: "/chat",
      icon: <MessagesSquare className="size-4" />,
      hint: "Ask questions about your documents",
    },
    {
      label: "Usage",
      href: "/usage",
      icon: <BarChart3 className="size-4" />,
      hint: "Your questions this month",
    },
  ].map((n) => ({ ...n, active: pathname.startsWith(n.href) }));
  return (
    <AppShell
      brand={
        <span className="inline-flex items-center gap-2">
          <Feather className="size-4 text-accent" /> Quill
        </span>
      }
      tagline="Answers from your documents, with sources"
      pageKey={pathname}
      nav={nav}
      renderLink={(item, className) => (
        <Link to={item.href} className={className}>
          {item.icon}
          {item.label}
        </Link>
      )}
      user={{ login: me.data.github_login }}
      userMenu={[{ label: "Sign out", onSelect: () => void logout() }]}
    >
      <Outlet />
    </AppShell>
  );
}
