/** Minimal toast store: `toast({title, tone})` from anywhere, `<Toaster />` once per app. */
import { X } from "lucide-react";
import { useSyncExternalStore } from "react";

import { cn } from "../lib/utils";

export type ToastTone = "info" | "success" | "error";

export interface ToastItem {
  id: number;
  title: string;
  description?: string;
  tone: ToastTone;
}

let items: ToastItem[] = [];
let nextId = 1;
const listeners = new Set<() => void>();

function publish(next: ToastItem[]): void {
  items = next;
  for (const l of listeners) l();
}

export function dismissToast(id: number): void {
  publish(items.filter((t) => t.id !== id));
}

export function toast(input: {
  title: string;
  description?: string;
  tone?: ToastTone;
  durationMs?: number;
}): number {
  const id = nextId++;
  const item: ToastItem = { id, title: input.title, tone: input.tone ?? "info" };
  if (input.description !== undefined) item.description = input.description;
  publish([...items.slice(-4), item]);
  setTimeout(() => {
    dismissToast(id);
  }, input.durationMs ?? 5000);
  return id;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

const toneClass: Record<ToastTone, string> = {
  info: "border-l-sev-info",
  success: "border-l-status-resolved",
  error: "border-l-sev-critical",
};

export function Toaster() {
  const current = useSyncExternalStore(
    subscribe,
    () => items,
    () => items,
  );
  return (
    <div
      aria-live="polite"
      className="pointer-events-none fixed right-4 bottom-4 z-[60] flex w-80 flex-col gap-2"
    >
      {current.map((t) => (
        <div
          key={t.id}
          role={t.tone === "error" ? "alert" : "status"}
          className={cn(
            "pointer-events-auto flex items-start gap-2 rounded-lg border border-l-4 border-border bg-bg p-3 text-sm shadow-lg",
            toneClass[t.tone],
          )}
        >
          <div className="flex-1">
            <p className="font-medium">{t.title}</p>
            {t.description && <p className="mt-0.5 text-text-muted">{t.description}</p>}
          </div>
          <button
            aria-label="Dismiss"
            onClick={() => {
              dismissToast(t.id);
            }}
            className="rounded p-0.5 text-text-muted hover:bg-surface-2"
          >
            <X className="size-4" />
          </button>
        </div>
      ))}
    </div>
  );
}
