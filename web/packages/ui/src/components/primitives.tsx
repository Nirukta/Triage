/** Small styled primitives (shadcn/ui style): inputs, badge, skeleton, progress, table, card. */
import type { ComponentProps, ReactNode } from "react";

import { cn } from "../lib/utils";

const field =
  "w-full rounded-md border border-border bg-bg px-3 text-sm text-text placeholder:text-text-muted focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-accent disabled:opacity-50";

export function Input({ className, ...props }: ComponentProps<"input">) {
  return <input className={cn(field, "h-9", className)} {...props} />;
}

export function Textarea({ className, ...props }: ComponentProps<"textarea">) {
  return <textarea className={cn(field, "min-h-24 py-2", className)} {...props} />;
}

export interface SelectOption {
  value: string;
  label: string;
}

/** Native select styled like the other fields (keyboard and screen-reader behaviour for free). */
export function Select({
  className,
  options,
  placeholder,
  ...props
}: ComponentProps<"select"> & { options: SelectOption[]; placeholder?: string }) {
  return (
    <select className={cn(field, "h-9 pr-8", className)} {...props}>
      {placeholder !== undefined && <option value="">{placeholder}</option>}
      {options.map((o) => (
        <option key={o.value} value={o.value}>
          {o.label}
        </option>
      ))}
    </select>
  );
}

export function Label({ className, ...props }: ComponentProps<"label">) {
  return <label className={cn("text-sm font-medium text-text", className)} {...props} />;
}

export type BadgeTone =
  | "neutral"
  | "accent"
  | "investigating"
  | "awaiting"
  | "resolved"
  | "inconclusive"
  | "critical"
  | "warning"
  | "info";

const tones: Record<BadgeTone, string> = {
  neutral: "border-border bg-surface-2 text-text-muted",
  accent: "border-accent/40 bg-accent/10 text-accent",
  investigating: "border-status-investigating/40 bg-status-investigating/10 text-status-investigating",
  awaiting: "border-status-awaiting/40 bg-status-awaiting/10 text-status-awaiting",
  resolved: "border-status-resolved/40 bg-status-resolved/10 text-status-resolved",
  inconclusive: "border-status-inconclusive/40 bg-status-inconclusive/10 text-status-inconclusive",
  critical: "border-sev-critical/40 bg-sev-critical/10 text-sev-critical",
  warning: "border-sev-warning/40 bg-sev-warning/10 text-sev-warning",
  info: "border-sev-info/40 bg-sev-info/10 text-sev-info",
};

export function Badge({
  className,
  tone = "neutral",
  ...props
}: ComponentProps<"span"> & { tone?: BadgeTone }) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-sm border px-1.5 py-px text-xs font-medium whitespace-nowrap",
        tones[tone],
        className,
      )}
      {...props}
    />
  );
}

export function Skeleton({ className, ...props }: ComponentProps<"div">) {
  return <div aria-hidden className={cn("animate-pulse rounded-md bg-surface-2", className)} {...props} />;
}

export function Progress({ value, className, label }: { value: number; className?: string; label?: string }) {
  const pct = Math.max(0, Math.min(100, value));
  return (
    <div
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(pct)}
      aria-label={label}
      className={cn("h-1.5 w-full overflow-hidden rounded-sm bg-surface-2", className)}
    >
      <div className="h-full bg-accent transition-[width] duration-500" style={{ width: `${pct}%` }} />
    </div>
  );
}

export function Separator({ className, vertical = false }: { className?: string; vertical?: boolean }) {
  return (
    <div
      role="separator"
      className={cn(vertical ? "w-px self-stretch" : "h-px w-full", "bg-border", className)}
    />
  );
}

export function ScrollArea({ className, ...props }: ComponentProps<"div">) {
  return <div className={cn("overflow-auto", className)} {...props} />;
}

export function Card({ className, ...props }: ComponentProps<"div">) {
  return <div className={cn("rounded-md border border-border bg-surface p-4", className)} {...props} />;
}

export function Table({ className, ...props }: ComponentProps<"table">) {
  return (
    <div className="w-full overflow-x-auto rounded-lg border border-border">
      <table className={cn("w-full border-collapse text-sm", className)} {...props} />
    </div>
  );
}

export function THead(props: ComponentProps<"thead">) {
  return (
    <thead
      className="bg-surface-2 text-left font-mono text-[11px] tracking-wider text-text-muted uppercase"
      {...props}
    />
  );
}

export function TH({ className, ...props }: ComponentProps<"th">) {
  return <th className={cn("px-3 py-2 font-medium", className)} {...props} />;
}

export function TR({ className, ...props }: ComponentProps<"tr">) {
  return <tr className={cn("border-t border-border", className)} {...props} />;
}

export function TD({ className, ...props }: ComponentProps<"td">) {
  return <td className={cn("px-3 py-2 align-middle", className)} {...props} />;
}

export function Kbd({ children }: { children: ReactNode }) {
  return (
    <kbd className="rounded border border-border bg-surface-2 px-1.5 py-0.5 font-mono text-xs text-text-muted">
      {children}
    </kbd>
  );
}
