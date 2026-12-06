import { describe, expect, it } from "vitest";

import { buttonVariants } from "../src/components/button";
import { cn } from "../src/lib/utils";

describe("cn", () => {
  it("joins classes and drops falsy values", () => {
    expect(cn("a", false, undefined, "b")).toBe("a b");
  });

  it("lets later Tailwind classes win over conflicting earlier ones", () => {
    expect(cn("px-2 text-sm", "px-4")).toBe("text-sm px-4");
  });
});

describe("buttonVariants", () => {
  it("defaults to the primary, medium button", () => {
    const classes = buttonVariants();
    expect(classes).toContain("bg-accent");
    expect(classes).toContain("h-9");
  });

  it("applies the requested variant", () => {
    expect(buttonVariants({ variant: "danger", size: "sm" })).toContain("bg-sev-critical");
  });
});
