import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { describe, expect, it, test } from "vitest";

import { refreshDocuments } from "../src/api";

test("refreshDocuments restarts a first load that started before the upload", async () => {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  let calls = 0;
  let releaseFirst: () => void = () => undefined;
  const firstStarted = new Promise<void>((started) => {
    const observer = new QueryObserver(qc, {
      queryKey: ["documents", "", ""],
      queryFn: async () => {
        calls += 1;
        const n = calls;
        if (n === 1) {
          started();
          // The first load fetched page 1 before the upload and is still paging.
          await new Promise<void>((r) => (releaseFirst = r));
          return ["old"];
        }
        return ["old", "uploaded"];
      },
    });
    observer.subscribe(() => undefined);
  });
  await firstStarted;

  const refresh = refreshDocuments(qc);
  releaseFirst();
  await refresh;

  expect(calls).toBe(2);
  expect(qc.getQueryData(["documents", "", ""])).toEqual(["old", "uploaded"]);
});

describe("processingStep", () => {
  it("moves forward through processing and has no step once settled", async () => {
    const { processingStep } = await import("../src/features/library/status");
    const order = ["uploaded", "parsing", "chunking", "embedding", "ready"].map((s) => processingStep(s)?.pct ?? -1);
    expect(order).toEqual([...order].sort((a, b) => a - b));
    expect(processingStep("embedding")?.text).toBe("Indexing for search");
    expect(processingStep("failed")).toBeNull();
  });
});
