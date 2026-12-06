import type { IncidentDetail, StepEvent } from "@triage/api-client";
import { describe, expect, it } from "vitest";

import {
  currentProposal,
  incidentReducer,
  initialLiveState,
  laneOf,
  type LiveAction,
  type LiveState,
  sortedHypotheses,
  stepperIndex,
  stepToEvent,
} from "../src/features/incident/reducer";

const AT = "2026-11-01T12:00:00Z";

function step(
  seq: number,
  step_type: string,
  content: Record<string, unknown> = {},
  agent = "orchestrator",
  tokens = 0,
): StepEvent {
  return {
    seq,
    incident_id: "i1",
    agent,
    step_type,
    content,
    tokens,
    latency_ms: 10,
    trace_id: null,
    at: AT,
  };
}

const ev = (event: string, data: unknown): LiveAction => ({ type: "event", event, data });

const run = (actions: LiveAction[], from: LiveState = initialLiveState) =>
  actions.reduce(incidentReducer, from);

const hyp = (seq: number, id: string, confidence: number, status = "open") =>
  ev("hypothesis", {
    seq,
    at: AT,
    id,
    statement: `h ${id}`,
    category: "code_bug",
    status,
    confidence,
    evidence_ids: [],
    round: 1,
  });

const proposal = (seq: number, id: string, status = "awaiting_approval", created_at = AT) =>
  ev("proposal", {
    seq,
    at: AT,
    id,
    action: "rollback_deploy",
    params: { sha: "abc" },
    hash: "f".repeat(64),
    hash_short: "ffffffff",
    risk: "medium",
    rationale: "r",
    undo: null,
    policy: { allowed: true, reasons: [] },
    status,
    created_at,
    expires_at: null,
  });

const detail = (extra: Partial<IncidentDetail> = {}): IncidentDetail => ({
  id: "i1",
  human_id: "INC-1",
  title: "Chat 5xx",
  severity: "critical",
  status: "investigating",
  service: "quill-api",
  opened_at: AT,
  diagnosed_at: null,
  resolved_at: null,
  triage_version: "x",
  agent_mode: "multi",
  prompt_versions: {},
  tokens_used: 100,
  cost_usd: 0,
  decision: null,
  top_root_cause: null,
  ttd_s: null,
  eval_run_id: null,
  is_replay_seed: false,
  alerts: [],
  hypotheses: [],
  evidence: [],
  proposals: [],
  approvals: [],
  executions: [],
  has_postmortem: false,
  trace_id: "0".repeat(32),
  ...extra,
});

describe("incidentReducer", () => {
  it("adds steps in seq order and tracks the active agent and tokens", () => {
    const s = run([
      ev("step", step(1, "node_start", { node: "plan" }, "orchestrator", 0)),
      ev("step", step(2, "thought", { text: "look at deploys" }, "orchestrator", 50)),
      ev("step", step(3, "node_end", {}, "orchestrator", 0)),
      ev("step", step(4, "node_start", { node: "telemetry" }, "telemetry")),
    ]);
    expect(s.steps.map((x) => x.seq)).toEqual([1, 2, 3, 4]);
    expect(s.activeAgent).toBe("telemetry");
    expect(s.tokens).toBe(50);
    expect(s.lastSeq).toBe(4);
  });

  it("drops duplicate events (reconnect replays) and ignores heartbeats and junk", () => {
    const a = ev("step", step(1, "thought", { text: "x" }, "orchestrator", 5));
    const s = run([a, a, ev("heartbeat", { at: AT }), ev("step", "not json"), ev("step", { no: "seq" })]);
    expect(s.steps).toHaveLength(1);
    expect(s.tokens).toBe(5);
  });

  it("places out-of-order events by seq", () => {
    const s = run([
      ev("step", step(3, "thought")),
      ev("step", step(1, "thought")),
      ev("step", step(2, "thought")),
    ]);
    expect(s.steps.map((x) => x.seq)).toEqual([1, 2, 3]);
  });

  it("keeps the status of the highest seq", () => {
    const s = run([
      ev("status", {
        seq: 5,
        status: "awaiting_approval",
        at: AT,
        agent: "system",
        step_type: "status",
        content: { status: "awaiting_approval" },
      }),
      ev("status", {
        seq: 2,
        status: "investigating",
        at: AT,
        agent: "system",
        step_type: "status",
        content: { status: "investigating" },
      }),
    ]);
    expect(s.status).toBe("awaiting_approval");
    expect(s.steps.map((x) => x.seq)).toEqual([2, 5]);
  });

  it("clears the active agent on a terminal status", () => {
    const s = run([
      ev("step", step(1, "node_start", {}, "telemetry")),
      ev("status", { seq: 2, status: "inconclusive", at: AT }),
    ]);
    expect(s.activeAgent).toBeNull();
  });

  it("upserts hypotheses, newer seq wins, and splits refuted ones", () => {
    const s = run([
      hyp(1, "a", 0.3),
      hyp(2, "b", 0.6),
      hyp(4, "a", 0.8, "supported"),
      hyp(3, "a", 0.1, "refuted"),
      hyp(5, "c", 0.2, "refuted"),
    ]);
    expect(s.hypotheses.a?.confidence).toBe(0.8);
    expect(s.hypotheses.a?.status).toBe("supported");
    const { active, refuted } = sortedHypotheses(s);
    expect(active.map((h) => h.id)).toEqual(["a", "b"]);
    expect(refuted.map((h) => h.id)).toEqual(["c"]);
  });

  it("tracks proposals and applies approval steps", () => {
    let s = run([
      proposal(1, "p1", "rejected_by_policy", "2026-11-01T12:00:00Z"),
      proposal(2, "p2", "awaiting_approval", "2026-11-01T12:01:00Z"),
    ]);
    expect(currentProposal(s)?.id).toBe("p2");
    s = run(
      [ev("step", step(3, "approval", { proposal_id: "p2", decision: "approve", channel: "web" }, "system"))],
      s,
    );
    expect(s.proposals.p2?.status).toBe("approved");
    expect(currentProposal(s)?.id).toBe("p2");
  });

  it("records task and report hand-offs for the graph", () => {
    let s = run([ev("step", step(1, "message", { task: { agent: "changes", goal: "g" } }))]);
    expect(s.lastHandoff).toEqual({ from: "orchestrator", to: "changes", seq: 1 });
    s = run([ev("step", step(2, "message", { report: { findings: 2 } }, "changes"))], s);
    expect(s.lastHandoff).toEqual({ from: "changes", to: "orchestrator", seq: 2 });
  });

  it("merges the initial GET without overriding streamed state", () => {
    const streamed = run([
      hyp(7, "a", 0.9, "supported"),
      ev("status", { seq: 8, status: "awaiting_approval", at: AT }),
    ]);
    const s = incidentReducer(streamed, {
      type: "init",
      incident: detail({
        status: "investigating",
        hypotheses: [
          {
            id: "a",
            statement: "old",
            category: "code_bug",
            status: "open",
            confidence: 0.2,
            round: 1,
            evidence_ids: [],
            updated_at: null,
          },
          {
            id: "z",
            statement: "z",
            category: "config",
            status: "open",
            confidence: 0.4,
            round: 1,
            evidence_ids: [],
            updated_at: null,
          },
        ],
      }),
    });
    expect(s.status).toBe("awaiting_approval");
    expect(s.hypotheses.a?.confidence).toBe(0.9);
    expect(s.hypotheses.z?.seq).toBe(-1);
    expect(s.tokens).toBe(100);
    const fresh = incidentReducer(initialLiveState, { type: "init", incident: detail() });
    expect(fresh.status).toBe("investigating");
    expect(incidentReducer(fresh, { type: "reset" })).toBe(initialLiveState);
  });
});

describe("helpers", () => {
  it("turns /steps items into stream events", () => {
    const h = { ...step(4, "hypothesis", { id: "a", confidence: 0.5 }), event: "hypothesis" };
    expect(stepToEvent(h)).toEqual({
      event: "hypothesis",
      data: { id: "a", confidence: 0.5, seq: 4, at: AT },
    });
    const st = { ...step(5, "status", { status: "resolved" }, "system"), event: "status" };
    expect(stepToEvent(st).data).toMatchObject({ status: "resolved", seq: 5 });
    expect(stepToEvent(step(6, "thought")).event).toBe("step");
    const replayed = run([h, st].map((x) => ({ type: "event" as const, ...stepToEvent(x) })));
    expect(replayed.status).toBe("resolved");
    expect(replayed.hypotheses.a?.confidence).toBe(0.5);
  });

  it("maps statuses to the stepper and agents to lanes", () => {
    expect(stepperIndex("queued")).toBe(0);
    expect(stepperIndex("awaiting_approval")).toBe(2);
    expect(stepperIndex("inconclusive")).toBe(5);
    expect(stepperIndex(null)).toBe(0);
    expect(laneOf("single")).toBe("orchestrator");
    expect(laneOf("changes")).toBe("changes");
  });
});
