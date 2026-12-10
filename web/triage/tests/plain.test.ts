import { describe, expect, it } from "vitest";

import { cleanExcerpt, connectionLabel, INCIDENT_STEPS, stepOf } from "../src/features/plain";

describe("stepOf", () => {
  it("maps each incident state to a step of the guide", () => {
    expect(INCIDENT_STEPS[stepOf("investigating")]?.title).toBe("Investigate");
    expect(INCIDENT_STEPS[stepOf("awaiting_approval")]?.title).toBe("You approve");
    expect(INCIDENT_STEPS[stepOf("verifying")]?.title).toBe("Fix and verify");
    expect(stepOf("resolved")).toBe(INCIDENT_STEPS.length);
  });
});

describe("cleanExcerpt", () => {
  it("drops markdown and the repeated title, and keeps the component and symptoms", () => {
    const text =
      "# Chat answers are slow Component: quill-api, LLM provider. Symptom family: latency. ## Symptoms - `QuillLatencySLO` fires.";
    expect(cleanExcerpt(text, "Chat answers are slow")).toEqual({
      component: "quill-api, LLM provider",
      preview: "QuillLatencySLO fires.",
    });
  });

  it("keeps plain text that has no sections", () => {
    expect(cleanExcerpt("Just a note.", "Title")).toEqual({ component: null, preview: "Just a note." });
  });
});

describe("connectionLabel", () => {
  it("names known connections and tidies unknown ones", () => {
    expect(connectionLabel("prometheus")).toBe("Metrics");
    expect(connectionLabel("new_thing")).toBe("new thing");
  });
});
