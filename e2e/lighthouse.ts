/**
 * Lighthouse on the key pages (spec: Quill frontend and Triage command center milestones):
 * performance and accessibility must both be at least 90.
 *
 *   make static && ENV=dev AUTH_TEST_HOOK=true make dev   # in another terminal
 *   make lighthouse                                        # E2E_BASE_URL overrides the target
 *
 * Playwright starts Chromium with a debugging port and signs in through the dev-only test hook;
 * Lighthouse then audits each page in that same browser profile, so it sees the signed-in app.
 * Desktop settings (the Triage command center is a desktop tool). HTML reports go to
 * e2e/lighthouse/; the exit code is 1 when any page scores below the threshold.
 */
import { mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";

import { type APIRequestContext, chromium } from "@playwright/test";
import lighthouse from "lighthouse";
import desktopConfig from "lighthouse/core/config/desktop-config.js";

const BASE = process.env.E2E_BASE_URL ?? "http://localhost:8000";
const PORT = 9333;
const THRESHOLD = 0.9;
const OUT = path.join(import.meta.dirname, "lighthouse");

const PAGES: { name: string; path: string }[] = [
  { name: "quill-library", path: "/quill/library" },
  { name: "quill-chat", path: "/quill/chat" },
  { name: "triage-incidents", path: "/incidents" },
  { name: "triage-replays", path: "/replays" },
];

async function firstReplay(request: APIRequestContext): Promise<string | null> {
  const res = await request.get(`${BASE}/api/replays`);
  if (!res.ok()) return null;
  const body = (await res.json()) as { items?: { id: string }[] };
  return body.items?.[0]?.id ?? null;
}

async function main(): Promise<number> {
  mkdirSync(OUT, { recursive: true });
  const profile = mkdtempSync(path.join(tmpdir(), "lighthouse-"));
  const context = await chromium.launchPersistentContext(profile, {
    headless: true,
    args: [`--remote-debugging-port=${String(PORT)}`],
  });
  let failed = 0;
  try {
    for (const [app, login] of [
      ["/api/auth/test-login", "lighthouse-viewer"],
      ["/quill/api/auth/test-login", "lighthouse-quill"],
    ] as const) {
      const res = await context.request.post(`${BASE}${app}`, { data: { github_login: login } });
      if (!res.ok())
        throw new Error(`${app}: ${String(res.status())} (start the app with ENV=dev AUTH_TEST_HOOK=true)`);
    }
    const replay = await firstReplay(context.request);
    const pages = replay
      ? [...PAGES, { name: "triage-replay", path: `/incidents/${replay}?replay=true` }]
      : PAGES;
    if (!replay) console.log("no replay seed loaded: skipping the replay page (make seed-replays)");

    for (const page of pages) {
      const result = await lighthouse(
        `${BASE}${page.path}`,
        { port: PORT, output: "html", logLevel: "error", onlyCategories: ["performance", "accessibility"] },
        desktopConfig,
      );
      if (!result) throw new Error(`${page.name}: Lighthouse returned no result`);
      writeFileSync(path.join(OUT, `${page.name}.html`), String(result.report));
      const scores = Object.fromEntries(
        Object.entries(result.lhr.categories).map(([id, c]) => [id, c.score ?? 0]),
      );
      const low = Object.entries(scores).filter(([, s]) => s < THRESHOLD);
      if (low.length) failed += 1;
      console.log(
        `${low.length ? "FAIL" : "ok  "} ${page.name}: ` +
          Object.entries(scores)
            .map(([id, s]) => `${id} ${String(Math.round(s * 100))}`)
            .join(", "),
      );
    }
  } finally {
    await context.close();
  }
  console.log(`reports: ${OUT}`);
  return failed ? 1 : 0;
}

process.exitCode = await main();
