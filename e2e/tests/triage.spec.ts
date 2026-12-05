import { expect, test } from "@playwright/test";

import { testLogin } from "./auth";

test.describe("Triage", () => {
  test("a recorded investigation plays back step by step", async ({ page }) => {
    const request = page.request;
    await testLogin(request, "triage", "e2e-viewer");
    const replays = await request.get("/api/replays");
    expect(replays.ok()).toBe(true);
    const { items } = (await replays.json()) as { items: { id: string; title: string }[] };
    test.skip(items.length === 0, "no replay seeds: run `make seed-replays` first");

    await page.goto("/replays");
    await page.getByRole("link", { name: "Play investigation" }).first().click();
    await expect(page).toHaveURL(/replay=true/);

    const steps = page.getByRole("list", { name: "Agent steps" }).getByRole("listitem");
    await expect(steps.first()).toBeVisible();
    const early = await steps.count();
    // Playback adds steps over time (recorded gaps are capped at a few seconds).
    await expect.poll(() => steps.count(), { timeout: 30_000 }).toBeGreaterThan(early);

    await page.getByRole("button", { name: "Pause replay" }).click();
    await expect(page.getByRole("button", { name: "Play replay" })).toBeVisible();
    await expect(page.getByRole("list", { name: "Investigation progress" })).toBeVisible();
  });

  test("viewers do not see admin pages", async ({ page }) => {
    const request = page.request;
    await testLogin(request, "triage", "e2e-viewer");
    await page.goto("/");
    const nav = page.getByRole("navigation");
    await expect(nav.getByRole("link", { name: "Incidents" })).toBeVisible();
    await expect(nav.getByRole("link", { name: "Chaos" })).toHaveCount(0);
    await expect(nav.getByRole("link", { name: "Settings" })).toHaveCount(0);

    await page.goto("/settings");
    await expect(page.getByText("Admins only")).toBeVisible();
    const settings = await request.get("/api/settings");
    expect(settings.status()).toBe(403);
  });

  /**
   * Needs a live incident awaiting approval in a test environment and a user with the approver role:
   * E2E_APPROVAL_INCIDENT=<incident id> E2E_APPROVER_LOGIN=<github login> make e2e
   */
  test("an approver approves a proposal and the incident resolves", async ({ page }) => {
    const request = page.request;
    const incident = process.env.E2E_APPROVAL_INCIDENT;
    const approver = process.env.E2E_APPROVER_LOGIN;
    test.skip(!incident || !approver, "set E2E_APPROVAL_INCIDENT and E2E_APPROVER_LOGIN");
    if (!incident || !approver) return;

    await testLogin(request, "triage", approver);
    await page.goto(`/incidents/${incident}`);
    await page.getByRole("button", { name: "Approve", exact: true }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Approve" }).click();
    // The stepper lists every stage, so check the incident itself.
    await expect
      .poll(
        async () => {
          const res = await request.get(`/api/incidents/${incident}`);
          return ((await res.json()) as { status: string }).status;
        },
        { timeout: 170_000, intervals: [5_000] },
      )
      .toBe("resolved");
  });
});
