import { expect, test } from "@playwright/test";

import { csrfHeaders, testLogin } from "./auth";

// A small document with one checkable fact; the title is unique per run so reruns never collide.
const STAMP = Date.now().toString(36);
const TITLE = `e2e-bike-storage-${STAMP}`;
const BODY = `# Bike storage

Bikes may be left in the basement bike room for at most 14 days.
Abandoned bikes are tagged on the first Monday of each month and removed a week later.
`;

test.describe("Quill: upload, ask, cite, rate", () => {
  // Embedding and answering need a live model; CI without the provider secrets sets E2E_SKIP_LLM.
  test.skip(process.env.E2E_SKIP_LLM === "true", "E2E_SKIP_LLM: no LLM keys in this environment");
  let documentId: string | null = null;

  test.afterEach(async ({ context }) => {
    const request = context.request;
    if (!documentId) return;
    await request.delete(`/quill/api/documents/${documentId}`, { headers: await csrfHeaders(context, "quill") });
    documentId = null;
  });

  test("login → upload → ready → ask → cited answer → thumbs down with reason", async ({ page, context }) => {
    const request = context.request;
    await testLogin(request, "quill", "e2e-quill");
    await page.goto("/quill/library");
    await expect(page.getByRole("heading", { name: "Library" })).toBeVisible();

    const uploaded = page.waitForResponse(
      (r) => r.url().endsWith("/quill/api/documents") && r.request().method() === "POST",
    );
    await page
      .getByLabel("Choose files to upload")
      .setInputFiles({ name: `${TITLE}.md`, mimeType: "text/markdown", buffer: Buffer.from(BODY) });
    const res = await uploaded;
    expect(res.ok()).toBe(true);
    documentId = ((await res.json()) as { id: string }).id;

    // The job runner parses and embeds the file; the badge follows the status stream.
    const card = page.getByRole("listitem").filter({ hasText: TITLE });
    await expect(card.getByText("Ready", { exact: true })).toBeVisible({ timeout: 120_000 });

    await card.getByRole("link", { name: TITLE }).click();
    await page.getByLabel("Question", { exact: true }).fill("How long can a bike stay in the bike room?");
    await page.getByRole("button", { name: "Send" }).click();

    const answer = page.getByRole("article", { name: "Answer" }).last();
    // An answer may cite the same source more than once.
    await expect(answer.getByRole("button", { name: /^Source 1/ }).first()).toBeVisible({ timeout: 120_000 });
    await expect(answer).toContainText("14");

    await answer.getByRole("button", { name: "Bad answer" }).click();
    await page.getByLabel("What was wrong? (optional)").fill("e2e: checking the feedback path");
    await page.getByRole("dialog").getByRole("button", { name: "Send" }).click();
    await expect(answer.getByRole("button", { name: "Bad answer" })).toHaveAttribute("aria-pressed", "true");

    // Cleanup runs in afterEach; this is just a guard that the context still holds the session.
    expect((await context.cookies()).some((c) => c.name === "quill_csrf")).toBe(true);
  });
});
