import { describe, expect, it } from "vitest";

import { statusLabel } from "../src/components/composites";

describe("statusLabel", () => {
  it("uses plain words for known states", () => {
    expect(statusLabel("awaiting_approval")).toBe("Needs approval");
    expect(statusLabel("embedding")).toBe("Indexing");
    expect(statusLabel("ready")).toBe("Ready");
  });

  it("falls back to a capitalised version of unknown states", () => {
    expect(statusLabel("some_new_state")).toBe("Some new state");
  });
});
