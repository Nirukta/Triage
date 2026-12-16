/** The apps Triage watches and the one the user picked (remembered in this browser). */
import { useSyncExternalStore } from "react";

export interface WatchedApp {
  id: string;
  name: string;
  description: string;
  href: string;
  ready: string;
}

export const APPS: WatchedApp[] = [
  {
    id: "quill",
    name: "Quill",
    description: "Answers questions from uploaded documents",
    href: "/quill/",
    ready: "/quill/api/ready",
  },
];

const KEY = "triage:app";
const listeners = new Set<() => void>();

function read(): string | null {
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

export function selectApp(id: string | null): void {
  try {
    if (id) localStorage.setItem(KEY, id);
    else localStorage.removeItem(KEY);
  } catch {
    /* private mode: the choice lasts for this page only */
  }
  listeners.forEach((l) => {
    l();
  });
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The app the user picked, or null when none is picked (texts then stay general). */
export function useSelectedApp(): WatchedApp | null {
  const id = useSyncExternalStore(subscribe, read, () => null);
  return APPS.find((a) => a.id === id) ?? null;
}

/** The picked app's name, or a general phrase for sentences like "when {name} misbehaves". */
export function appName(app: WatchedApp | null, general = "your app"): string {
  return app?.name ?? general;
}
