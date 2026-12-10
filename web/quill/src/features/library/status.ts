import type { DocumentStatus } from "@triage/api-client";

/** Statuses after which a document no longer changes on its own. */
export const FINAL: readonly DocumentStatus[] = ["ready", "failed", "quarantined"];

export function isFinal(status: string): boolean {
  return (FINAL as readonly string[]).includes(status);
}

/** How far along processing is, for the progress bar, and what it means in plain words. */
const PROGRESS: Record<string, { pct: number; text: string }> = {
  uploaded: { pct: 10, text: "Waiting to be read" },
  parsing: { pct: 35, text: "Reading the file" },
  chunking: { pct: 60, text: "Splitting into passages" },
  embedding: { pct: 85, text: "Indexing for search" },
  ready: { pct: 100, text: "Ready for questions" },
};

export function processingStep(status: string): { pct: number; text: string } | null {
  return PROGRESS[status] ?? null;
}
