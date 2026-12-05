import type { DocumentStatus } from "@triage/api-client";

/** Statuses after which a document no longer changes on its own. */
export const FINAL: readonly DocumentStatus[] = ["ready", "failed", "quarantined"];

export function isFinal(status: string): boolean {
  return (FINAL as readonly string[]).includes(status);
}
