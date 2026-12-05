import type { APIRequestContext, BrowserContext } from "@playwright/test";

type App = "quill" | "triage";

const AUTH: Record<App, string> = { quill: "/quill/api/auth", triage: "/api/auth" };
const CSRF: Record<App, string> = { quill: "quill_csrf", triage: "triage_csrf" };

/**
 * Signs in through the dev-only test hook (`POST .../auth/test-login`, needs ENV=dev|test and
 * AUTH_TEST_HOOK=true). The session cookies land in the browser context.
 */
export async function testLogin(request: APIRequestContext, app: App, githubLogin: string): Promise<string> {
  const res = await request.post(`${AUTH[app]}/test-login`, { data: { github_login: githubLogin } });
  if (res.status() === 404) {
    throw new Error("test-login is off: start the app with ENV=dev AUTH_TEST_HOOK=true");
  }
  if (!res.ok()) throw new Error(`test-login failed: ${String(res.status())} ${await res.text()}`);
  const body = (await res.json()) as { id: string };
  return body.id;
}

/** Headers for a state-changing API call made outside the UI (cleanup). */
export async function csrfHeaders(context: BrowserContext, app: App): Promise<Record<string, string>> {
  const cookie = (await context.cookies()).find((c) => c.name === CSRF[app]);
  return cookie ? { "X-CSRF-Token": cookie.value } : {};
}
