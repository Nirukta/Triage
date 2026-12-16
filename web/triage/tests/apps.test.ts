import { describe, expect, it } from "vitest";

import { APPS, appName } from "../src/features/apps";
import { incidentSteps } from "../src/features/plain";

describe("app-specific text", () => {
  it("names no app until one is picked", () => {
    const quill = APPS.find((a) => a.id === "quill") ?? null;
    expect(appName(null)).toBe("your app");
    expect(appName(quill)).toBe("Quill");
    expect(JSON.stringify(incidentSteps().map((s) => s.text))).not.toContain("Quill");
    expect(JSON.stringify(incidentSteps("Quill").map((s) => s.text))).toContain("Quill");
  });
});
