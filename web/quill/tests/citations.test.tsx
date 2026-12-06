// @vitest-environment jsdom
import type { Citation } from "@triage/api-client";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { AnswerText } from "../src/features/chat/citations";
import { splitCitations } from "../src/features/chat/segments";
import { findSnippet, matchingItems, normalise } from "../src/features/viewer/highlight";

afterEach(cleanup);

const cite = (n: number, title: string, page: number | null = null): Citation => ({
  n,
  chunk_id: `c${String(n)}`,
  document_id: `d${String(n)}`,
  document_title: title,
  page,
  snippet: `snippet ${String(n)}`,
});

describe("splitCitations", () => {
  it("splits text and markers, including adjacent ones", () => {
    expect(splitCitations("You get 25 days [1][2]. Carry over 5 [3]")).toEqual([
      { kind: "text", text: "You get 25 days " },
      { kind: "cite", n: 1 },
      { kind: "cite", n: 2 },
      { kind: "text", text: ". Carry over 5 " },
      { kind: "cite", n: 3 },
    ]);
  });

  it("leaves text without markers alone", () => {
    expect(splitCitations("I couldn't find this in your documents.")).toEqual([{ kind: "text", text: "I couldn't find this in your documents." }]);
    expect(splitCitations("")).toEqual([]);
  });
});

describe("AnswerText", () => {
  it("renders chips with accessible source names", () => {
    render(<AnswerText text="Leave is 25 days [1] and 5 carry over [2]." citations={[cite(1, "Annual leave policy", 2), cite(2, "Handbook")]} />);
    expect(screen.getByRole("button", { name: "Source 1: Annual leave policy, page 2" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Source 2: Handbook" })).toBeTruthy();
    expect(screen.getByText(/Leave is 25 days/)).toBeTruthy();
  });

  it("still renders a marker without a matching citation", () => {
    render(<AnswerText text="See [7]." citations={[]} />);
    expect(screen.getByRole("button", { name: "Source 7" })).toBeTruthy();
  });
});

describe("snippet matching", () => {
  it("finds snippets with loose whitespace and trailing ellipsis", () => {
    const text = "Intro.\n\nFull-time staff get 25 working\ndays of paid leave per year. More text.";
    const range = findSnippet(text, "Full-time staff get 25 working days of paid leave…");
    expect(range).not.toBeNull();
    const [a, b] = range ?? [0, 0];
    expect(text.slice(a, b)).toBe("Full-time staff get 25 working\ndays of paid leave");
  });

  it("falls back to the longest matching prefix and gives up on short or missing text", () => {
    const text = "Expenses over £50 need a receipt from the supplier.";
    expect(findSnippet(text, "Expenses over £50 need a receipt and manager sign-off")).toEqual([0, "Expenses over £50 need a receipt".length]);
    expect(findSnippet(text, "ab")).toBeNull();
    expect(findSnippet(text, "Nothing like this sentence appears in the text at all")).toBeNull();
  });

  it("picks PDF text items inside the snippet", () => {
    expect(normalise("  A  b\nC ")).toBe("a b c");
    expect(matchingItems(["Annual leave", "is", "25 working days", "Other"], "annual leave is 25 working days per year")).toEqual([0, 2]);
  });
});
