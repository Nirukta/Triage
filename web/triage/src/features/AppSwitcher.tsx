/** Top-bar picker: every watched app with its live status; pick one or open it in a new tab. */
import { Button, cn, Popover } from "@triage/ui";
import { useQuery } from "@tanstack/react-query";
import { Check, ChevronDown, ExternalLink } from "lucide-react";
import { useState } from "react";

import { useOverview } from "../api";
import { APPS, selectApp, useSelectedApp, type WatchedApp } from "./apps";

type Health = "up" | "down" | "checking";

function useAppHealth(app: WatchedApp): Health {
  const q = useQuery({
    queryKey: ["app-ready", app.id],
    queryFn: async () => (await fetch(app.ready)).ok,
    refetchInterval: 30_000,
    retry: false,
  });
  if (q.isPending) return "checking";
  return q.data ? "up" : "down";
}

function AppStatus({ app }: { app: WatchedApp }) {
  const health = useAppHealth(app);
  // Every incident today belongs to the one watched app, so the overview count is its count.
  const overview = useOverview();
  const open = overview.data?.open_incidents ?? 0;
  const [tone, text] =
    health === "checking" || (health === "up" && overview.isPending)
      ? ["bg-text-muted", "Checking…"]
      : health === "down"
        ? ["bg-sev-critical", "Not responding"]
        : open > 0
          ? ["bg-status-awaiting", `${String(open)} open incident${open === 1 ? "" : "s"}`]
          : ["bg-status-resolved", "Running normally"];
  return (
    <span className="inline-flex items-center gap-1.5 text-xs text-text-muted">
      <span aria-hidden className={cn("size-1.5 rounded-[1px]", tone)} />
      {text}
    </span>
  );
}

/** One row of the picker: a choice (All apps, or one app with its status) and its Open link. */
function Choice({
  title,
  text,
  active,
  onPick,
  app,
}: {
  title: string;
  text: string;
  active: boolean;
  onPick: () => void;
  app?: WatchedApp;
}) {
  return (
    <li className="flex items-start gap-2 border-b border-border px-3 py-2.5 last:border-b-0">
      <button
        type="button"
        className="flex min-w-0 flex-1 gap-2 text-left"
        aria-pressed={active}
        onClick={onPick}
      >
        <Check className={cn("mt-0.5 size-4 shrink-0 text-accent", !active && "invisible")} />
        <span className="min-w-0">
          <span className={cn("block text-sm font-medium", active && "text-accent")}>{title}</span>
          <span className="block text-xs text-text-muted">{text}</span>
          {app && <AppStatus app={app} />}
        </span>
      </button>
      {app && (
        <Button asChild size="sm" variant="ghost" className="shrink-0">
          <a href={app.href} target="_blank" rel="noopener" aria-label={`Open ${app.name} in a new tab`}>
            Open <ExternalLink className="size-3.5" />
          </a>
        </Button>
      )}
    </li>
  );
}

/** Top-bar picker. "All apps" is first and the default; picking an app makes the pages talk about it. */
export function AppSwitcher() {
  const selected = useSelectedApp();
  const [open, setOpen] = useState(false);
  const pick = (id: string | null) => {
    selectApp(id);
    setOpen(false);
  };
  return (
    <Popover
      open={open}
      onOpenChange={setOpen}
      className="w-80 p-0"
      trigger={
        <Button size="sm" variant="outline">
          <span className="text-text-muted">Pick your app:</span>
          {selected ? selected.name : "All apps"}
          <ChevronDown className="size-3.5" />
        </Button>
      }
    >
      <p className="border-b border-border px-3 py-2 font-mono text-[11px] tracking-wider text-text-muted uppercase">
        Pick your app
      </p>
      <ul>
        <Choice
          title="All apps"
          text="Every app Triage watches, in one view"
          active={!selected}
          onPick={() => {
            pick(null);
          }}
        />
        {APPS.map((app) => (
          <Choice
            key={app.id}
            title={app.name}
            text={app.description}
            app={app}
            active={selected?.id === app.id}
            onPick={() => {
              pick(app.id);
            }}
          />
        ))}
      </ul>
    </Popover>
  );
}
