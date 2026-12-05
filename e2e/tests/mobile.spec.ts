import { expect, type Page, test } from "@playwright/test";

import { testLogin } from "./auth";

// Spec: both apps work at 390 px. No page may scroll sideways, and the main heading must be visible.
async function fitsWidth(page: Page, path: string, heading: string) {
  await page.goto(path);
  await expect(page.getByRole("heading", { name: heading, level: 1 })).toBeVisible();
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow, `${path} scrolls sideways by ${String(overflow)} px`).toBeLessThanOrEqual(0);
}

test("Quill pages fit a 390 px screen", async ({ page }) => {
  await testLogin(page.request, "quill", "e2e-quill");
  await fitsWidth(page, "/quill/library", "Library");
  await fitsWidth(page, "/quill/usage", "Usage");
});

test("Triage pages fit a 390 px screen", async ({ page }) => {
  await testLogin(page.request, "triage", "e2e-viewer");
  await fitsWidth(page, "/incidents", "Incidents");
  await fitsWidth(page, "/replays", "Replays");
  await fitsWidth(page, "/eval", "Evaluation");
});
