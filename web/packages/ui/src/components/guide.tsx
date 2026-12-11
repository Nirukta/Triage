/** Small helpers that explain the interface: info tips, a clickable step guide, a dismissible card. */
import { Check, HelpCircle, X } from "lucide-react";
import { type ReactNode, useState } from "react";

import { cn } from "../lib/utils";
import { Button } from "./button";
import { Tooltip } from "./overlays";

/** A "?" icon that explains a term on hover or keyboard focus. */
export function InfoTip({ children, label = "What is this?" }: { children: ReactNode; label?: string }) {
  return (
    <Tooltip content={children}>
      <button
        type="button"
        aria-label={label}
        className="inline-flex size-4 items-center justify-center rounded-full text-text-muted hover:text-text focus-visible:outline-2 focus-visible:outline-accent"
      >
        <HelpCircle className="size-3.5" />
      </button>
    </Tooltip>
  );
}

export interface Step {
  title: string;
  text: ReactNode;
  icon?: ReactNode;
}

/**
 * Numbered steps in a row. Clicking a step shows its explanation below. With `current`, earlier
 * steps show as done and the current one is highlighted (progress of one incident or document).
 */
export function StepGuide({
  steps,
  current,
  compact = false,
  className,
}: {
  steps: Step[];
  current?: number;
  compact?: boolean;
  className?: string;
}) {
  const [open, setOpen] = useState<number>(current ?? 0);
  const shown = steps[open];
  return (
    <div className={className}>
      <ol
        className="grid divide-x divide-border overflow-hidden rounded-sm border border-border"
        style={{ gridTemplateColumns: `repeat(${String(steps.length)}, minmax(0, 1fr))` }}
        aria-label="Steps"
      >
        {steps.map((s, i) => {
          const done = current !== undefined && i < current;
          const active = current === i;
          const selected = !compact && open === i;
          return (
            <li key={s.title} className="min-w-0">
              <button
                type="button"
                onClick={() => {
                  setOpen(i);
                }}
                aria-pressed={selected}
                aria-current={active ? "step" : undefined}
                className={cn(
                  "relative flex h-full w-full flex-col gap-1 px-3 py-2.5 text-left transition-colors hover:bg-surface-2",
                  selected && "bg-surface-2",
                  (selected || active) &&
                    "after:absolute after:inset-x-0 after:top-0 after:h-0.5 after:bg-accent",
                )}
              >
                <span
                  className={cn(
                    "flex items-center gap-1 font-mono text-[11px]",
                    done ? "text-status-resolved" : active ? "text-accent" : "text-text-muted",
                  )}
                >
                  {done ? <Check className="size-3" /> : null}
                  {String(i + 1).padStart(2, "0")}
                </span>
                <span
                  className={cn(
                    "truncate text-sm",
                    selected || active ? "font-medium text-text" : "text-text-muted",
                  )}
                >
                  {s.title}
                </span>
              </button>
            </li>
          );
        })}
      </ol>
      {!compact && shown && (
        <p key={open} className="animate-in mt-3 text-sm text-text-muted">
          <span className="font-medium text-text">{shown.title}. </span>
          {shown.text}
        </p>
      )}
    </div>
  );
}

function readDismissed(key: string): boolean {
  try {
    return localStorage.getItem(`dismissed:${key}`) === "1";
  } catch {
    return false;
  }
}

/** A card the user can close; remembered in this browser. "Show again" links can call `reset`. */
export function GuideCard({
  id,
  title,
  children,
  className,
}: {
  id: string;
  title: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  const [hidden, setHidden] = useState(() => readDismissed(id));
  if (hidden) return null;
  return (
    <section
      aria-label={typeof title === "string" ? title : "Guide"}
      className={cn(
        "animate-in relative rounded-md border border-border border-l-2 border-l-accent bg-surface p-4",
        className,
      )}
    >
      <div className="mb-3 flex items-start justify-between gap-2">
        <h2 className="font-mono text-[11px] tracking-wider text-text-muted uppercase">{title}</h2>
        <Button
          variant="ghost"
          size="icon"
          className="size-7"
          aria-label="Hide this guide"
          onClick={() => {
            try {
              localStorage.setItem(`dismissed:${id}`, "1");
            } catch {
              /* private mode: hide for this visit only */
            }
            setHidden(true);
          }}
        >
          <X className="size-4" />
        </Button>
      </div>
      {children}
    </section>
  );
}
