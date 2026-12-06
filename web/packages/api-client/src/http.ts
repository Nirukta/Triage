/**
 * Thin `fetch` wrapper (spec section 15): same-origin cookies, the `X-CSRF-Token` header on
 * writes, JSON error bodies parsed into `ApiError`, and a redirect to the app's login on 401.
 */

/** The shared error body of every API: `{"error": {"code", "message", "details"}}`. */
export interface ApiErrorBody {
  error: { code: string; message: string; details?: Record<string, unknown> };
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown>;

  constructor(status: number, body: ApiErrorBody) {
    super(body.error.message);
    this.name = "ApiError";
    this.status = status;
    this.code = body.error.code;
    this.details = body.error.details ?? {};
  }
}

export interface ClientConfig {
  /** Cookie holding the CSRF token for this app (`triage_csrf` or `quill_csrf`). */
  csrfCookie: string;
  /** Login endpoint for 401 redirects; `next` is appended. */
  loginUrl: string;
  /** Requests that may answer 401 without redirecting (e.g. `/auth/me` on the landing page). */
  noRedirect?: (path: string) => boolean;
}

export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "DELETE";
  json?: unknown;
  form?: FormData;
  query?: Record<string, string | number | boolean | null | undefined>;
  signal?: AbortSignal;
  headers?: Record<string, string>;
}

export function readCookie(
  name: string,
  source: string = typeof document === "undefined" ? "" : document.cookie,
): string | null {
  for (const part of source.split(";")) {
    const [key, ...rest] = part.trim().split("=");
    if (key === name) return decodeURIComponent(rest.join("="));
  }
  return null;
}

export function withQuery(path: string, query?: RequestOptions["query"]): string {
  if (!query) return path;
  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(query)) {
    if (v !== undefined && v !== null && v !== "") params.set(k, String(v));
  }
  const qs = params.toString();
  return qs ? `${path}${path.includes("?") ? "&" : "?"}${qs}` : path;
}

function isErrorBody(value: unknown): value is ApiErrorBody {
  if (typeof value !== "object" || value === null || !("error" in value)) return false;
  const err = value.error;
  return typeof err === "object" && err !== null && "message" in err;
}

export async function toApiError(resp: Response): Promise<ApiError> {
  let body: unknown;
  try {
    body = await resp.json();
  } catch {
    body = null;
  }
  if (isErrorBody(body)) return new ApiError(resp.status, body);
  return new ApiError(resp.status, {
    error: { code: `http_${resp.status}`, message: resp.statusText || "Request failed" },
  });
}

export interface Client {
  request<T>(path: string, options?: RequestOptions): Promise<T>;
  /** Raw response for streams; errors are thrown as `ApiError` like `request`. */
  raw(path: string, options?: RequestOptions): Promise<Response>;
  loginHref(next?: string): string;
  headers(write: boolean): Record<string, string>;
}

export function createClient(config: ClientConfig): Client {
  const loginHref = (next?: string) => {
    const target =
      next ?? (typeof window === "undefined" ? "/" : window.location.pathname + window.location.search);
    return withQuery(config.loginUrl, { next: target });
  };

  const headers = (write: boolean): Record<string, string> => {
    const out: Record<string, string> = { Accept: "application/json" };
    const csrf = write ? readCookie(config.csrfCookie) : null;
    if (csrf) out["X-CSRF-Token"] = csrf;
    return out;
  };

  async function raw(path: string, options: RequestOptions = {}): Promise<Response> {
    const method = options.method ?? (options.json !== undefined || options.form ? "POST" : "GET");
    const init: RequestInit = {
      method,
      credentials: "include",
      headers: { ...headers(method !== "GET"), ...options.headers },
      signal: options.signal ?? null,
    };
    if (options.form) {
      init.body = options.form;
    } else if (options.json !== undefined) {
      init.body = JSON.stringify(options.json);
      (init.headers as Record<string, string>)["Content-Type"] = "application/json";
    }
    const resp = await fetch(withQuery(path, options.query), init);
    if (resp.status === 401 && typeof window !== "undefined" && !config.noRedirect?.(path)) {
      window.location.assign(loginHref());
    }
    if (!resp.ok) throw await toApiError(resp);
    return resp;
  }

  async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
    const resp = await raw(path, options);
    if (resp.status === 204) return undefined as T;
    const type = resp.headers.get("content-type") ?? "";
    return (type.includes("json") ? await resp.json() : await resp.text()) as T;
  }

  return { request, raw, loginHref, headers };
}
