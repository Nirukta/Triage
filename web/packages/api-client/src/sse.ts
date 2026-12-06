/**
 * Server-sent events over `fetch` + `ReadableStream`, so cookies and custom headers work
 * (spec section 15): `useEventStream` for GET streams with reconnect and `Last-Event-ID`,
 * `useSSEStream` for POST-initiated streams (Quill chat and summaries).
 */
import { useCallback, useEffect, useRef, useState } from "react";

import { type Client, toApiError } from "./http";

export interface SSEMessage {
  event: string;
  data: string;
  id: string | null;
}

/** Incremental SSE parser: feed text chunks, get complete messages. Comments are dropped. */
export class SSEParser {
  private buffer = "";
  private event = "";
  private data: string[] = [];
  private id: string | null = null;

  feed(chunk: string): SSEMessage[] {
    this.buffer += chunk.replace(/\r\n?/g, "\n");
    const out: SSEMessage[] = [];
    let newline = this.buffer.indexOf("\n");
    while (newline >= 0) {
      const line = this.buffer.slice(0, newline);
      this.buffer = this.buffer.slice(newline + 1);
      if (line === "") {
        if (this.data.length > 0) {
          out.push({ event: this.event || "message", data: this.data.join("\n"), id: this.id });
        }
        this.event = "";
        this.data = [];
        this.id = null;
      } else if (!line.startsWith(":")) {
        const colon = line.indexOf(":");
        const field = colon < 0 ? line : line.slice(0, colon);
        let value = colon < 0 ? "" : line.slice(colon + 1);
        if (value.startsWith(" ")) value = value.slice(1);
        if (field === "event") this.event = value;
        else if (field === "data") this.data.push(value);
        else if (field === "id") this.id = value;
      }
      newline = this.buffer.indexOf("\n");
    }
    return out;
  }
}

export function parseData(message: SSEMessage): unknown {
  try {
    return JSON.parse(message.data) as unknown;
  } catch {
    return message.data;
  }
}

/** Reads an SSE response body to the end, calling `onMessage` for each event. */
export async function readStream(
  resp: Response,
  onMessage: (m: SSEMessage) => void,
  signal?: AbortSignal,
): Promise<void> {
  const body = resp.body;
  if (!body) return;
  const reader = body.pipeThrough(new TextDecoderStream()).getReader();
  const parser = new SSEParser();
  try {
    for (;;) {
      if (signal?.aborted) break;
      const { value, done } = await reader.read();
      if (done) break;
      for (const m of parser.feed(value)) onMessage(m);
    }
  } finally {
    reader.releaseLock();
  }
}

export type StreamStatus = "connecting" | "open" | "closed";

export const BACKOFF_MIN_MS = 1_000;
export const BACKOFF_MAX_MS = 30_000;

export function nextBackoff(previous: number): number {
  return Math.min(BACKOFF_MAX_MS, Math.max(BACKOFF_MIN_MS, previous * 2));
}

export interface EventStreamOptions {
  onEvent: (event: string, data: unknown, id: string | null) => void;
  /** Resume after this event id (sent as `Last-Event-ID`). */
  lastEventId?: string | null;
  enabled?: boolean;
}

/** GET stream with automatic reconnect (1 s doubling to 30 s) resuming from the last event id. */
export function useEventStream(
  client: Client,
  url: string | null,
  options: EventStreamOptions,
): { status: StreamStatus } {
  const [status, setStatus] = useState<StreamStatus>("connecting");
  const onEvent = useRef(options.onEvent);
  const lastId = useRef<string | null>(options.lastEventId ?? null);
  useEffect(() => {
    onEvent.current = options.onEvent;
  });
  const enabled = options.enabled ?? true;

  useEffect(() => {
    if (!url || !enabled) return;
    const abort = new AbortController();
    let delay = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const connect = async (): Promise<void> => {
      setStatus("connecting");
      try {
        const headers: Record<string, string> = { Accept: "text/event-stream" };
        if (lastId.current) headers["Last-Event-ID"] = lastId.current;
        const resp = await client.raw(url, { headers, signal: abort.signal });
        setStatus("open");
        delay = 0;
        await readStream(
          resp,
          (m) => {
            if (m.id) lastId.current = m.id;
            onEvent.current(m.event, parseData(m), m.id);
          },
          abort.signal,
        );
      } catch (err) {
        if (abort.signal.aborted) return;
        if (err instanceof Error && "status" in err && (err as { status: number }).status < 500) {
          setStatus("closed");
          return; // 4xx: retrying will not help
        }
      }
      if (abort.signal.aborted) return;
      setStatus("connecting");
      delay = nextBackoff(delay);
      timer = setTimeout(() => void connect(), delay);
    };

    void connect();
    return () => {
      abort.abort();
      if (timer) clearTimeout(timer);
      setStatus("closed");
    };
  }, [client, url, enabled]);

  return { status: url && enabled ? status : "closed" };
}

export interface SSEStreamHandle {
  status: "idle" | "streaming" | "done" | "error";
  error: Error | null;
  start: (url: string, body?: unknown) => Promise<void>;
  cancel: () => void;
}

/** POST-initiated stream: `start(url, body)` streams events into `onEvent` until the server ends it. */
export function useSSEStream(
  client: Client,
  onEvent: (event: string, data: unknown) => void,
): SSEStreamHandle {
  const [status, setStatus] = useState<SSEStreamHandle["status"]>("idle");
  const [error, setError] = useState<Error | null>(null);
  const abort = useRef<AbortController | null>(null);
  const handler = useRef(onEvent);
  useEffect(() => {
    handler.current = onEvent;
  });

  const cancel = useCallback(() => {
    abort.current?.abort();
    abort.current = null;
  }, []);

  const start = useCallback(
    async (url: string, body?: unknown) => {
      cancel();
      const controller = new AbortController();
      abort.current = controller;
      setStatus("streaming");
      setError(null);
      try {
        const resp = await fetch(url, {
          method: "POST",
          credentials: "include",
          headers: {
            ...client.headers(true),
            Accept: "text/event-stream",
            "Content-Type": "application/json",
          },
          body: JSON.stringify(body ?? {}),
          signal: controller.signal,
        });
        if (!resp.ok) throw await toApiError(resp);
        await readStream(
          resp,
          (m) => {
            handler.current(m.event, parseData(m));
          },
          controller.signal,
        );
        setStatus("done");
      } catch (err) {
        if (controller.signal.aborted) {
          setStatus("idle");
          return;
        }
        setError(err instanceof Error ? err : new Error(String(err)));
        setStatus("error");
      }
    },
    [cancel, client],
  );

  useEffect(() => cancel, [cancel]);
  return { status, error, start, cancel };
}
