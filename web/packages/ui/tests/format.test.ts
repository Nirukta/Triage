import { describe, expect, it } from "vitest";

import { parseDiff } from "../src/components/composites";
import { formatBytes, formatCost, formatDuration, formatPercent, secondsBetween, timeAgo } from "../src/lib/format";

describe("format", () => {
  it("formats durations", () => {
    expect(formatDuration(null)).toBe("-");
    expect(formatDuration(42)).toBe("42s");
    expect(formatDuration(125)).toBe("2m 5s");
    expect(formatDuration(3 * 3600 + 120)).toBe("3h 2m");
    expect(formatDuration(50 * 3600)).toBe("2d 2h");
  });

  it("formats money, percentages and sizes", () => {
    expect(formatCost(0)).toBe("$0");
    expect(formatCost(0.0042)).toBe("$0.0042");
    expect(formatCost(1.5)).toBe("$1.50");
    expect(formatPercent(0.873, 1)).toBe("87.3%");
    expect(formatBytes(2048)).toBe("2 KB");
    expect(formatBytes(3 * 1024 * 1024)).toBe("3.0 MB");
  });

  it("formats relative times", () => {
    const now = Date.parse("2026-11-01T12:00:00Z");
    expect(timeAgo("2026-11-01T11:58:00Z", now)).toBe("2 minutes ago");
    expect(timeAgo("2026-11-01T11:59:55Z", now)).toBe("just now");
    expect(timeAgo(null, now)).toBe("-");
    expect(secondsBetween("2026-11-01T12:00:00Z", "2026-11-01T12:05:00Z")).toBe(300);
  });
});

describe("parseDiff", () => {
  it("classifies unified diff lines", () => {
    const lines = parseDiff("--- a/x.py\n+++ b/x.py\n@@ -1,2 +1,2 @@\n-old\n+new\n same");
    expect(lines.map((l) => l.kind)).toEqual(["file", "file", "hunk", "del", "add", "ctx"]);
  });
});
