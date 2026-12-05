import type { EvalResult, EvalRun, EvidenceItem, StepEvent } from "@triage/api-client";
import { describe, expect, it } from "vitest";

import {
  ablationLabel,
  ablationRows,
  costAccuracy,
  heatColor,
  heatInk,
  heatmap,
  mean,
  runKind,
  trend,
} from "../src/features/eval/runs";
import { describeStep } from "../src/features/incident/describe";
import { evidenceView, spanBars } from "../src/features/incident/evidence";
import { validateBudgets } from "../src/routes/settings";

function item(source: string, summary: unknown, extra: Partial<EvidenceItem> = {}): EvidenceItem {
  return {
    id: "e1",
    source,
    tool: "t",
    query: {},
    finding: "f",
    link: null,
    window: null,
    suspicious: false,
    created_at: null,
    summary: summary as EvidenceItem["summary"],
    ...extra,
  };
}

describe("evidenceView", () => {
  it("spreads metric sparkline points across the evidence window", () => {
    const view = evidenceView(
      item(
        "metrics",
        {
          series: [
            {
              labels: { __name__: "x", route: "/chat" },
              sparkline: [1, 2, 3],
              baseline: { median: 1 },
              change_ratio: 3,
            },
          ],
        },
        { window: ["2026-11-01T12:00:00Z", "2026-11-01T12:00:02Z"] },
      ),
    );
    expect(view.kind).toBe("metrics");
    if (view.kind !== "metrics") return;
    const s = view.series[0];
    expect(s?.label).toBe("route=/chat");
    expect(s?.points.map((p) => p.t - Date.parse("2026-11-01T12:00:00Z"))).toEqual([0, 1000, 2000]);
    expect(s?.baselineMedian).toBe(1);
    expect(s?.incidentMedian).toBeNull();
    expect(s?.changeRatio).toBe(3);
  });

  it("falls back to JSON when a metric has no points", () => {
    expect(evidenceView(item("metrics", { series: [{ sparkline: [] }] })).kind).toBe("json");
  });

  it("reads log templates and flags new ones", () => {
    const view = evidenceView(
      item("logs", {
        total_lines: 40,
        templates: [{ template: "timeout <*>", count: 30, level: "error", is_new_since_start: true }],
      }),
    );
    expect(view).toEqual({
      kind: "logs",
      totalLines: 40,
      templates: [{ template: "timeout <*>", count: 30, level: "error", isNew: true }],
    });
  });

  it("renders git and config changes as a diff", () => {
    const git = evidenceView(
      item("git", { commits: [{ diff: "-a\n+b" }, { diff: "" }, { diff: "+c" }], message: "Fix" }),
    );
    expect(git).toEqual({ kind: "diff", diff: "-a\n+b\n+c", title: "Fix" });
    const cfg = evidenceView(item("config", { diff: "-x\n+y", key: "rag.top_k" }));
    expect(cfg).toEqual({ kind: "diff", diff: "-x\n+y", title: "rag.top_k" });
    expect(evidenceView(item("git", { commits: [] })).kind).toBe("json");
  });

  it("tabulates anomaly signals in both shapes", () => {
    expect(evidenceView(item("anomaly", { signals: [{ name: "p95", z: 4.25, value: 2 }] }))).toEqual({
      kind: "table",
      rows: [["p95", "z=4.3 value=2"]],
    });
    expect(evidenceView(item("anomaly", { signals: { error_rate: 0.12345, count: 3 } }))).toEqual({
      kind: "table",
      rows: [
        ["error_rate", "0.123"],
        ["count", "3"],
      ],
    });
  });

  it("uses the full result when there is no summary, and JSON for unknown sources", () => {
    const view = evidenceView(item("knowledge", null, { full_result: { a: 1 } }));
    expect(view).toEqual({ kind: "json", value: { a: 1 } });
  });
});

describe("spanBars", () => {
  it("nests critical-path spans inside their parents and counts errors", () => {
    const out = spanBars({
      duration_ms: 1000,
      errors: [{}, {}],
      critical_path: [
        { name: "POST /chat", service: "quill", duration_ms: 1000 },
        { name: "llm.chat", service: "quill", duration_ms: 600, self_ms: 590, attrs: { status: "error" } },
        { name: "http", duration_ms: 100 },
      ],
    });
    expect(out.totalMs).toBe(1000);
    expect(out.errors).toBe(2);
    expect(out.spans.map((s) => [s.name, s.offsetMs, s.durationMs])).toEqual([
      ["POST /chat", 0, 1000],
      ["llm.chat", 400, 600],
      ["http", 900, 100],
    ]);
    expect(out.spans[1]?.error).toBe(true);
    expect(out.spans[1]?.selfMs).toBe(590);
    expect(out.spans[0]?.error).toBe(false);
  });

  it("uses the longest span when the total is missing", () => {
    expect(spanBars({ critical_path: [{ duration_ms: 50 }, { duration_ms: 20 }] }).totalMs).toBe(50);
    expect(spanBars(null)).toEqual({ spans: [], totalMs: 0, errors: 0 });
  });
});

describe("describeStep", () => {
  const step = (step_type: string, content: Record<string, unknown>): StepEvent => ({
    seq: 1,
    incident_id: "i1",
    agent: "telemetry",
    step_type,
    content,
    tokens: 0,
    latency_ms: 0,
    trace_id: null,
    at: "2026-11-01T12:00:00Z",
  });

  it("describes each step type in one line", () => {
    expect(
      describeStep(step("tool_call", { tool: "query_logs", args: { service: "quill", level: "error" } })),
    ).toBe("query_logs(service=quill, level=error)");
    expect(describeStep(step("tool_result", { tool: "query_logs", error: { code: "timeout" } }))).toBe(
      "query_logs failed: timeout",
    );
    expect(describeStep(step("tool_result", { tool: "query_logs", evidence_id: "e1" }))).toBe(
      "query_logs returned evidence",
    );
    expect(describeStep(step("message", { report: { findings: 1 } }))).toBe("Report: 1 finding");
    expect(describeStep(step("message", { validator: { ok: false } }))).toBe("Validator: not grounded");
    expect(describeStep(step("hypothesis", { confidence: 0.8, statement: "Pool too small" }))).toBe(
      "Hypothesis (0.80): Pool too small",
    );
    expect(describeStep(step("status", { status: "awaiting_approval" }))).toBe("Status: awaiting approval");
    expect(describeStep(step("approval", { decision: "approved", by: "ana", channel: "slack" }))).toBe(
      "approved by ana via slack",
    );
    expect(describeStep(step("verification", { verdict: "not_recovered" }))).toBe(
      "Verification: not recovered",
    );
    expect(describeStep(step("something_new", {}))).toBe("something_new");
  });

  it("clips long text", () => {
    const text = describeStep(step("thought", { text: "x".repeat(300) }));
    expect(text).toHaveLength(140);
    expect(text.endsWith("…")).toBe(true);
  });
});

function run(
  id: string,
  config: Record<string, unknown>,
  summary: Record<string, unknown> | null,
  extra: Partial<EvalRun> = {},
): EvalRun {
  return {
    id,
    mode: "replay",
    config,
    git_sha: `${id}abcdef0123`,
    started_at: `2026-11-0${id.slice(-1)}T00:00:00Z`,
    finished_at: "2026-11-09T00:00:00Z",
    summary,
    ...extra,
  };
}

const ci = (m: number) => ({ mean: m, lo: m - 0.1, hi: m + 0.1, n: 10 });

describe("eval runs", () => {
  const full1 = run(
    "r1",
    { agent_mode: "multi", knowledge: true },
    { overall: { top1: ci(0.5), cost_usd: ci(0.2) } },
  );
  const full2 = run(
    "r2",
    { agent_mode: "multi", knowledge: true },
    { overall: { top1: ci(0.7), top3: ci(0.9), cost_usd: ci(0.3) } },
  );
  const single = run("r3", { agent_mode: "single", knowledge: false }, { overall: { top1: ci(0.4) } });
  const live = run("r4", {}, { overall: { top1: ci(0.6) } }, { mode: "live" });
  const rag = run("r5", { suite: "quill_rag" }, { overall: { faithfulness: ci(0.9) } }, { mode: "live" });
  const red = run("r6", { redteam: ["R1"] }, { cases: [] }, { mode: "live" });
  const runs = [full1, full2, single, live, rag, red];

  it("tells the suites apart", () => {
    expect(runs.map(runKind)).toEqual(["agent", "agent", "agent", "agent", "rag", "redteam"]);
  });

  it("reads metrics defensively", () => {
    expect(mean(full2, "top3")).toBe(0.9);
    expect(mean(full1, "top3")).toBeNull();
    expect(mean(red, "top1")).toBeNull();
    expect(mean(run("r7", {}, null), "top1")).toBeNull();
  });

  it("labels ablations by what they turn off", () => {
    expect(ablationLabel(full1)).toBe("Full system");
    expect(ablationLabel(single)).toBe("Single agent, no knowledge");
    expect(ablationLabel(live)).toBe("Live");
  });

  it("keeps the latest finished replay run per ablation, full system first", () => {
    const rows = ablationRows([single, full1, full2, live, run("r8", {}, null, { finished_at: null })]);
    expect(rows.map((r) => [r.label, r.run])).toEqual([
      ["Full system", "r2"],
      ["Single agent, no knowledge", "r3"],
    ]);
    expect(rows[0]?.top1_err?.map((x) => +x.toFixed(2))).toEqual([0.1, 0.1]);
  });

  it("plots cost against accuracy only where both exist", () => {
    expect(costAccuracy(runs).map((p) => p.run)).toEqual(["r1", "r2"]);
  });

  it("orders a trend oldest first, per suite and mode", () => {
    expect(trend([full2, live, full1], "top1", "agent", "replay").map((p) => [p.sha, p.value])).toEqual([
      ["r1abcde", 0.5],
      ["r2abcde", 0.7],
    ]);
    expect(trend(runs, "faithfulness", "rag").map((p) => p.run)).toEqual(["r5"]);
  });
});

describe("heatmap", () => {
  const result = (scenario: string, variant: string, top1: unknown): EvalResult => ({
    id: `${scenario}${variant}${String(top1)}`,
    scenario,
    variant,
    repeat: 0,
    incident_id: null,
    scores: { top1 },
    judge: null,
    human_label: null,
  });

  it("averages top-1 per scenario and variant in a fixed variant order", () => {
    const { rows, cols, cells } = heatmap([
      result("S02", "noisy", 1),
      result("S01", "compound", 0),
      result("S01", "clean", 1),
      result("S01", "clean", 0),
      result("S01", "noisy", null),
    ]);
    expect(rows).toEqual(["S01", "S02"]);
    expect(cols).toEqual(["clean", "noisy", "compound"]);
    expect(cells("S01").map((c) => [c.variant, c.mean, c.n])).toEqual([
      ["clean", 0.5, 2],
      ["noisy", null, 1],
      ["compound", 0, 1],
    ]);
    expect(cells("S02")[0]).toEqual({ scenario: "S02", variant: "clean", mean: null, n: 0 });
  });

  it("darkens with the value and flips the ink on dark cells", () => {
    expect(heatColor(null)).toBe("var(--surface-2)");
    expect(heatColor(0)).toContain(" 8%");
    expect(heatColor(1)).toContain(" 90%");
    expect(heatColor(2)).toContain(" 90%");
    expect(heatInk(0.2)).toBe("var(--text)");
    expect(heatInk(0.9)).toBe("var(--accent-fg)");
  });
});

describe("validateBudgets", () => {
  const ok = {
    tokens: "150000",
    rounds: "3",
    telemetry_calls: "12",
    changes_calls: "10",
    single_calls: "22",
    wall_clock_s: "480",
  };

  it("accepts whole numbers in range", () => {
    expect(validateBudgets(ok)).toEqual({});
  });

  it("rejects blanks, fractions and out-of-range values", () => {
    expect(validateBudgets({ ...ok, tokens: "", rounds: "2.5", wall_clock_s: "10" })).toEqual({
      tokens: "Enter a whole number",
      rounds: "Enter a whole number",
      wall_clock_s: "Between 60 and 3600",
    });
  });
});
