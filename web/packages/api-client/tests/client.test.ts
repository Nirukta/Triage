import { describe, expect, it, vi } from "vitest";

import { ApiError, createClient, nextBackoff, readCookie, SSEParser, toApiError, withQuery } from "../src";

describe("SSEParser", () => {
  it("parses events split across chunks and drops comments", () => {
    const p = new SSEParser();
    expect(p.feed("id: 3\nevent: step\nda")).toEqual([]);
    const out = p.feed('ta: {"a":1}\n\n: keep-alive\n\nevent: token\ndata: hi\r\n\r\n');
    expect(out).toEqual([
      { event: "step", data: '{"a":1}', id: "3" },
      { event: "token", data: "hi", id: null },
    ]);
  });

  it("joins multi-line data and defaults the event name", () => {
    const p = new SSEParser();
    expect(p.feed("data: a\ndata: b\n\n")).toEqual([{ event: "message", data: "a\nb", id: null }]);
  });
});

describe("helpers", () => {
  it("backs off from 1 s doubling to 30 s", () => {
    let d = 0;
    const seen: number[] = [];
    for (let i = 0; i < 7; i++) {
      d = nextBackoff(d);
      seen.push(d);
    }
    expect(seen).toEqual([1000, 2000, 4000, 8000, 16000, 30000, 30000]);
  });

  it("reads cookies and builds queries", () => {
    expect(readCookie("triage_csrf", "a=1; triage_csrf=x%3Dy; b=2")).toBe("x=y");
    expect(readCookie("missing", "a=1")).toBeNull();
    expect(withQuery("/api/incidents", { status: "open", cursor: null, q: "" })).toBe("/api/incidents?status=open");
  });

  it("parses error bodies into ApiError", async () => {
    const resp = new Response(JSON.stringify({ error: { code: "not_found", message: "Nope", details: { id: "1" } } }), {
      status: 404,
    });
    const err = await toApiError(resp);
    expect(err).toBeInstanceOf(ApiError);
    expect([err.status, err.code, err.message, err.details]).toEqual([404, "not_found", "Nope", { id: "1" }]);
    const plain = await toApiError(new Response("oops", { status: 502, statusText: "Bad Gateway" }));
    expect([plain.code, plain.message]).toEqual(["http_502", "Bad Gateway"]);
  });
});

describe("createClient", () => {
  it("sends JSON with credentials and throws ApiError", async () => {
    const fetchMock = vi.fn(() => Promise.resolve(new Response(JSON.stringify({ ok: true }), { headers: { "content-type": "application/json" } })));
    vi.stubGlobal("fetch", fetchMock);
    const client = createClient({ csrfCookie: "triage_csrf", loginUrl: "/api/auth/login" });
    await expect(client.request("/api/x", { json: { a: 1 } })).resolves.toEqual({ ok: true });
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/x");
    expect(init.method).toBe("POST");
    expect(init.credentials).toBe("include");
    expect(init.body).toBe('{"a":1}');

    fetchMock.mockImplementationOnce(() => Promise.resolve(new Response(JSON.stringify({ error: { code: "bad", message: "Bad" } }), { status: 400 })));
    await expect(client.request("/api/x")).rejects.toMatchObject({ status: 400, code: "bad" });
    vi.unstubAllGlobals();
  });
});
