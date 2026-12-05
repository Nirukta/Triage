/** Composites shared by both apps (spec section 15). */
import { AlertTriangle, Inbox, Menu, Monitor, Moon, Sun } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { formatDuration, timeAgo } from "../lib/format";
import { type Theme, useTheme } from "../lib/theme";
import { cn } from "../lib/utils";
import { Button } from "./button";
import { DropdownMenu, type MenuItem } from "./overlays";
import { Badge, type BadgeTone, Skeleton } from "./primitives";

// ------------------------------------------------------------------ app shell
export interface NavItem {
  label: string;
  href: string;
  icon?: ReactNode;
  active?: boolean;
}

export interface AppShellProps {
  brand: ReactNode;
  nav: NavItem[];
  /** Renders a nav link; apps pass their router's Link. */
  renderLink: (item: NavItem, className: string) => ReactNode;
  user?: { login: string | null; role?: string | null } | null;
  userMenu?: MenuItem[];
  topBar?: ReactNode;
  children: ReactNode;
}

export function ThemeToggle() {
  const [theme, setTheme] = useTheme();
  const order: Theme[] = ["system", "light", "dark"];
  const next = order[(order.indexOf(theme) + 1) % order.length] ?? "system";
  const Icon = theme === "light" ? Sun : theme === "dark" ? Moon : Monitor;
  return (
    <Button
      variant="ghost"
      size="icon"
      aria-label={`Theme: ${theme}. Switch to ${next}`}
      onClick={() => {
        setTheme(next);
      }}
    >
      <Icon className="size-4" />
    </Button>
  );
}

export function AppShell({ brand, nav, renderLink, user, userMenu, topBar, children }: AppShellProps) {
  const [open, setOpen] = useState(false);
  const linkClass = (active?: boolean) =>
    cn(
      "flex items-center gap-2 rounded-md px-3 py-2 text-sm",
      active ? "bg-surface-2 font-medium text-text" : "text-text-muted hover:bg-surface-2 hover:text-text",
    );
  return (
    <div className="flex min-h-screen bg-bg text-text">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:absolute focus:top-2 focus:left-2 focus:z-50 focus:rounded focus:bg-bg focus:p-2"
      >
        Skip to content
      </a>
      <aside
        className={cn(
          "fixed inset-y-0 left-0 z-30 w-56 flex-col border-r border-border bg-surface p-3 md:static md:flex",
          open ? "flex" : "hidden",
        )}
      >
        <div className="mb-4 px-2 py-1 text-base font-semibold">{brand}</div>
        <nav aria-label="Main" className="flex flex-col gap-1">
          {nav.map((item) => (
            <div
              key={item.href}
              onClick={() => {
                setOpen(false);
              }}
            >
              {renderLink(item, linkClass(item.active))}
            </div>
          ))}
        </nav>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 flex h-14 items-center gap-2 border-b border-border bg-bg/90 px-4 backdrop-blur">
          <Button
            variant="ghost"
            size="icon"
            className="md:hidden"
            aria-label="Open navigation"
            onClick={() => {
              setOpen((o) => !o);
            }}
          >
            <Menu className="size-4" />
          </Button>
          <div className="flex flex-1 items-center gap-2">{topBar}</div>
          <ThemeToggle />
          {user?.login ? (
            <DropdownMenu
              label={user.role ? `${user.login} · ${user.role}` : user.login}
              items={userMenu ?? []}
              trigger={
                <Button variant="outline" size="sm" aria-label="User menu">
                  {user.login}
                </Button>
              }
            />
          ) : null}
        </header>
        <main id="main" className="min-w-0 flex-1 p-4 md:p-6">
          {children}
        </main>
      </div>
    </div>
  );
}

export function PageHeader({
  title,
  description,
  actions,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-lg font-semibold">{title}</h1>
        {description && <p className="mt-1 text-sm text-text-muted">{description}</p>}
      </div>
      {actions && <div className="flex items-center gap-2">{actions}</div>}
    </div>
  );
}

// ------------------------------------------------------------------ states
export function EmptyState({
  title,
  description,
  action,
  icon,
}: {
  title: string;
  description?: ReactNode;
  action?: ReactNode;
  icon?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-border p-10 text-center">
      <div className="text-text-muted">{icon ?? <Inbox className="size-8" />}</div>
      <p className="font-medium">{title}</p>
      {description && <p className="max-w-md text-sm text-text-muted">{description}</p>}
      {action && <div className="mt-2">{action}</div>}
    </div>
  );
}

export function ErrorState({
  error,
  onRetry,
  title = "Something went wrong",
}: {
  error?: unknown;
  onRetry?: () => void;
  title?: string;
}) {
  const message = error instanceof Error ? error.message : typeof error === "string" ? error : null;
  return (
    <div
      role="alert"
      className="flex flex-col items-center justify-center gap-2 rounded-lg border border-sev-critical/40 p-8 text-center"
    >
      <AlertTriangle className="size-7 text-sev-critical" />
      <p className="font-medium">{title}</p>
      {message && <p className="max-w-md text-sm text-text-muted">{message}</p>}
      {onRetry && (
        <Button variant="outline" size="sm" className="mt-2" onClick={onRetry}>
          Retry
        </Button>
      )}
    </div>
  );
}

export function LoadingRows({ rows = 5, className }: { rows?: number; className?: string }) {
  return (
    <div className={cn("flex flex-col gap-2", className)} aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} className="h-10 w-full" />
      ))}
    </div>
  );
}

// ------------------------------------------------------------------ stats and badges
export function StatCard({
  label,
  value,
  hint,
  loading,
}: {
  label: string;
  value: ReactNode;
  hint?: ReactNode;
  loading?: boolean;
}) {
  return (
    <div className="rounded-lg border border-border bg-surface p-4">
      <p className="text-xs text-text-muted">{label}</p>
      {loading ? (
        <Skeleton className="mt-2 h-7 w-20" />
      ) : (
        <p className="mt-1 text-xl font-semibold tabular-nums">{value}</p>
      )}
      {hint && <p className="mt-1 text-xs text-text-muted">{hint}</p>}
    </div>
  );
}

const STATUS_TONE: Record<string, BadgeTone> = {
  queued: "neutral",
  investigating: "investigating",
  awaiting_approval: "awaiting",
  remediating: "investigating",
  verifying: "investigating",
  resolved: "resolved",
  inconclusive: "inconclusive",
  closed: "neutral",
  ready: "resolved",
  failed: "critical",
  quarantined: "warning",
  parsing: "investigating",
  chunking: "investigating",
  embedding: "investigating",
  supported: "resolved",
  refuted: "inconclusive",
  open: "investigating",
};

export function statusLabel(status: string): string {
  return status.replace(/_/g, " ");
}

export function StatusBadge({ status, className }: { status: string; className?: string }) {
  return (
    <Badge tone={STATUS_TONE[status] ?? "neutral"} className={className}>
      {statusLabel(status)}
    </Badge>
  );
}

export function SeverityBadge({ severity }: { severity: string }) {
  const tone: BadgeTone = severity === "critical" ? "critical" : severity === "warning" ? "warning" : "info";
  return <Badge tone={tone}>{severity}</Badge>;
}

/** Relative time that refreshes every 30 s; the full timestamp is in the title. */
export function TimeAgo({ iso, className }: { iso: string | null | undefined; className?: string }) {
  const [, tick] = useState(0);
  useEffect(() => {
    const t = setInterval(() => {
      tick((n) => n + 1);
    }, 30_000);
    return () => {
      clearInterval(t);
    };
  }, []);
  if (!iso) return <span className={className}>-</span>;
  return (
    <time dateTime={iso} title={new Date(iso).toLocaleString()} className={className}>
      {timeAgo(iso)}
    </time>
  );
}

/** Seconds since `since`, ticking every second (incident timers). */
export function Timer({ since, until }: { since: string; until?: string | null }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (until) return;
    const t = setInterval(() => {
      setNow(Date.now());
    }, 1000);
    return () => {
      clearInterval(t);
    };
  }, [until]);
  const end = until ? Date.parse(until) : now;
  return <span className="tabular-nums">{formatDuration((end - Date.parse(since)) / 1000)}</span>;
}

// ------------------------------------------------------------------ content viewers
export function JsonViewer({ value, className }: { value: unknown; className?: string }) {
  return (
    <pre
      className={cn(
        "max-h-96 overflow-auto rounded-md border border-border bg-surface p-3 font-mono text-xs leading-relaxed",
        className,
      )}
    >
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

export function MarkdownView({ markdown, className }: { markdown: string; className?: string }) {
  return (
    <div
      className={cn(
        "max-w-none text-sm leading-relaxed [&_a]:text-accent [&_a]:underline [&_code]:rounded [&_code]:bg-surface-2 [&_code]:px-1 [&_h1]:mt-4 [&_h1]:text-lg [&_h1]:font-semibold [&_h2]:mt-4 [&_h2]:text-base [&_h2]:font-semibold [&_h3]:mt-3 [&_h3]:font-semibold [&_li]:ml-5 [&_ol]:list-decimal [&_p]:my-2 [&_pre]:overflow-auto [&_pre]:rounded-md [&_pre]:bg-surface [&_pre]:p-3 [&_table]:my-2 [&_td]:border [&_td]:border-border [&_td]:px-2 [&_th]:border [&_th]:border-border [&_th]:px-2 [&_ul]:list-disc",
        className,
      )}
    >
      <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml>
        {markdown}
      </ReactMarkdown>
    </div>
  );
}

export interface DiffLine {
  kind: "add" | "del" | "ctx" | "hunk" | "file";
  text: string;
}

/** Classifies unified-diff lines for rendering (pure, tested). */
export function parseDiff(diff: string): DiffLine[] {
  return diff.split("\n").map((text): DiffLine => {
    if (text.startsWith("+++") || text.startsWith("---") || text.startsWith("diff "))
      return { kind: "file", text };
    if (text.startsWith("@@")) return { kind: "hunk", text };
    if (text.startsWith("+")) return { kind: "add", text };
    if (text.startsWith("-")) return { kind: "del", text };
    return { kind: "ctx", text };
  });
}

const KEYWORDS =
  /\b(def|class|return|import|from|async|await|if|else|for|in|const|let|function|export|None|True|False|null|true|false)\b/g;

function highlight(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  for (const m of text.matchAll(KEYWORDS)) {
    const at = m.index;
    if (at > last) out.push(text.slice(last, at));
    out.push(
      <span key={at} className="text-chart-6">
        {m[0]}
      </span>,
    );
    last = at + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

const DIFF_CLASS: Record<DiffLine["kind"], string> = {
  add: "bg-status-resolved/10 text-text",
  del: "bg-sev-critical/10 text-text",
  ctx: "text-text-muted",
  hunk: "bg-surface-2 text-sev-info",
  file: "font-semibold text-text",
};

export function CodeDiff({ diff, className }: { diff: string; className?: string }) {
  const lines = parseDiff(diff);
  return (
    <pre
      className={cn(
        "max-h-[28rem] overflow-auto rounded-md border border-border bg-surface py-2 font-mono text-xs leading-5",
        className,
      )}
    >
      {lines.map((l, i) => (
        <div key={i} className={cn("px-3 whitespace-pre", DIFF_CLASS[l.kind])}>
          {l.kind === "add" || l.kind === "del" || l.kind === "ctx" ? highlight(l.text) : l.text}
        </div>
      ))}
    </pre>
  );
}
