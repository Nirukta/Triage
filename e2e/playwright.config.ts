import { defineConfig, devices } from "@playwright/test";

/**
 * Browser tests against a running stack (`make e2e`). Start the app first with the test login hook:
 *   ENV=dev AUTH_TEST_HOOK=true make dev        (after `pnpm build`, so FastAPI serves both frontends)
 * E2E_BASE_URL points elsewhere (default http://localhost:8000).
 */
export default defineConfig({
  testDir: "./tests",
  outputDir: "./results",
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  // Ingestion and LLM answers are real: allow for a slow free-tier provider.
  timeout: 180_000,
  expect: { timeout: 30_000 },
  reporter: process.env.CI ? [["github"], ["html", { open: "never", outputFolder: "report" }]] : "list",
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:8000",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"] }, testIgnore: /mobile\.spec\.ts/ },
    {
      name: "mobile",
      use: { ...devices["Pixel 7"], viewport: { width: 390, height: 844 } },
      testMatch: /mobile\.spec\.ts/,
    },
  ],
});
