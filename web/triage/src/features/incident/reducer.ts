/**
 * Live investigation state (spec section 15): `incidentReducer(state, action)` folds the initial
 * `GET /api/incidents/{id}` and every stream event (`step`, `hypothesis`, `status`, `proposal`)
 * into one view model. Events carry `seq`; duplicates are dropped and out-of-order events are
 * placed by `seq`, so a reconnect replaying old events, or replay mode, gives the same state.
 */
import type { Hypothesis, IncidentDetail, IncidentStatus, Proposal, StepEvent } from "@triage/api-client";

export interface LiveState {
  incident: IncidentDetail | null;
  steps: StepEvent[]; // sorted by seq, unique
  seen: ReadonlySet<number>;
  lastSeq: number;
  status: IncidentStatus | null;
  statusSeq: number;
  hypotheses: Record<string, Hypothesis & { seq: number }>;
  proposals: Record<string, Proposal & { seq: number }>;
  /** Agent whose node is running (node_start without its node_end yet). */
  activeAgent: string | null;
  /** Last task/report hand-off between agents, for the graph's edge animation. */
  lastHandoff: { from: string; to: string; seq: number } | null;
  tokens: number;
}

export type LiveAction =
  | { type: "init"; incident: IncidentDetail }
  | { type: "event"; event: string; data: unknown }
  | { type: "reset" };

export const initialLiveState: LiveState = {
  incident: null,
  steps: [],
  seen: new Set(),
  lastSeq: 0,
  status: null,
  statusSeq: -1,
  hypotheses: {},
  proposals: {},
  activeAgent: null,
  lastHandoff: null,
  tokens: 0,
};

type Obj = Record<string, unknown>;

function isObj(v: unknown): v is Obj {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function num(v: unknown, fallback = 0): number {
  return typeof v === "number" && Number.isFinite(v) ? v : fallback;
}

/** A `/steps` item (step dict + `event`) as the `(event, data)` pair the stream would send. */
export function stepToEvent(item: StepEvent): { event: string; data: unknown } {
  const event = item.event ?? "step";
  if (event === "hypothesis" || event === "proposal")
    return { event, data: { ...item.content, seq: item.seq, at: item.at } };
  if (event === "status") return { event, data: { ...item, status: item.content.status } };
  return { event: "step", data: item };
}

function insertStep(steps: StepEvent[], step: StepEvent): StepEvent[] {
  const last = steps[steps.length - 1];
  if (!last || last.seq < step.seq) return [...steps, step];
  const i = steps.findIndex((s) => s.seq > step.seq);
  return [...steps.slice(0, i), step, ...steps.slice(i)];
}

function asStep(data: Obj, stepType: string): StepEvent {
  return {
    seq: num(data.seq),
    incident_id: typeof data.incident_id === "string" ? data.incident_id : "",
    agent: typeof data.agent === "string" ? data.agent : "orchestrator",
    step_type: typeof data.step_type === "string" ? data.step_type : stepType,
    content: isObj(data.content) ? data.content : data,
    tokens: num(data.tokens),
    latency_ms: num(data.latency_ms),
    trace_id: typeof data.trace_id === "string" ? data.trace_id : null,
    at: typeof data.at === "string" ? data.at : new Date(0).toISOString(),
  };
}

function withStep(state: LiveState, step: StepEvent): LiveState {
  const seen = new Set(state.seen);
  seen.add(step.seq);
  let { activeAgent, lastHandoff } = state;
  if (step.seq >= state.lastSeq) {
    if (step.step_type === "node_start") activeAgent = step.agent;
    else if (step.step_type === "node_end" && activeAgent === step.agent) activeAgent = null;
    if (step.step_type === "message" && isObj(step.content.task)) {
      const to = step.content.task.agent;
      if (typeof to === "string") lastHandoff = { from: "orchestrator", to, seq: step.seq };
    }
    if (step.step_type === "message" && isObj(step.content.report)) {
      lastHandoff = { from: step.agent, to: "orchestrator", seq: step.seq };
    }
  }
  return {
    ...state,
    seen,
    steps: insertStep(state.steps, step),
    lastSeq: Math.max(state.lastSeq, step.seq),
    tokens: state.tokens + step.tokens,
    activeAgent,
    lastHandoff,
  };
}

const TERMINAL: readonly string[] = ["resolved", "inconclusive", "closed"];

export function incidentReducer(state: LiveState, action: LiveAction): LiveState {
  if (action.type === "reset") return initialLiveState;
  if (action.type === "init") {
    const inc = action.incident;
    const hypotheses = { ...state.hypotheses };
    for (const h of inc.hypotheses) {
      const prev = hypotheses[h.id];
      // Initial rows are seq -1: anything streamed (even before the GET returned) wins.
      if (!prev) hypotheses[h.id] = { ...h, seq: -1 };
    }
    const proposals = { ...state.proposals };
    for (const p of inc.proposals) {
      if (!proposals[p.id]) proposals[p.id] = { ...p, seq: -1 };
    }
    return {
      ...state,
      incident: inc,
      status: state.statusSeq >= 0 ? state.status : inc.status,
      hypotheses,
      proposals,
      tokens: Math.max(state.tokens, inc.tokens_used),
    };
  }

  const { event, data } = action;
  if (!isObj(data) || event === "heartbeat") return state;
  const seq = num(data.seq, -1);
  if (seq < 0 || state.seen.has(seq)) return state;

  if (event === "status") {
    const status = data.status as IncidentStatus | undefined;
    const next = withStep(state, asStep(data, "status"));
    if (!status || seq < state.statusSeq) return next;
    return {
      ...next,
      status,
      statusSeq: seq,
      activeAgent: TERMINAL.includes(status) ? null : next.activeAgent,
    };
  }
  if (event === "hypothesis") {
    const id = typeof data.id === "string" ? data.id : null;
    const next = withStep(state, {
      ...asStep({ ...data, content: data }, "hypothesis"),
      agent: "orchestrator",
    });
    if (!id) return next;
    const prev = state.hypotheses[id];
    if (prev && prev.seq > seq) return next;
    const merged = { ...(prev ?? {}), ...data, seq } as unknown as Hypothesis & { seq: number };
    return { ...next, hypotheses: { ...next.hypotheses, [id]: merged } };
  }
  if (event === "proposal") {
    const id = typeof data.id === "string" ? data.id : null;
    const next = withStep(state, {
      ...asStep({ ...data, content: data }, "proposal"),
      agent: "orchestrator",
    });
    if (!id) return next;
    const prev = state.proposals[id];
    if (prev && prev.seq > seq) return next;
    const merged = { ...(prev ?? {}), ...data, seq } as unknown as Proposal & { seq: number };
    return { ...next, proposals: { ...next.proposals, [id]: merged } };
  }
  // `step`: every other step type, including approvals (which change proposal status).
  const step = asStep(data, "message");
  let next = withStep(state, step);
  if (step.step_type === "approval" && typeof step.content.proposal_id === "string") {
    const pid = step.content.proposal_id;
    const p = next.proposals[pid];
    const decision = step.content.decision;
    if (p && p.seq <= seq && typeof decision === "string") {
      const status = decision === "approve" ? "approved" : decision === "reject" ? "rejected" : decision;
      next = { ...next, proposals: { ...next.proposals, [pid]: { ...p, status, seq } } };
    }
  }
  return next;
}

// ------------------------------------------------------------------ selectors
export function sortedHypotheses(state: LiveState): { active: Hypothesis[]; refuted: Hypothesis[] } {
  const all = Object.values(state.hypotheses).sort((a, b) => b.confidence - a.confidence);
  return {
    active: all.filter((h) => h.status !== "refuted"),
    refuted: all.filter((h) => h.status === "refuted"),
  };
}

/** The proposal the action bar shows: the newest one, preferring one that awaits approval. */
export function currentProposal(state: LiveState): Proposal | null {
  const all = Object.values(state.proposals).sort(
    (a, b) => (a.created_at ?? "").localeCompare(b.created_at ?? "") || a.seq - b.seq,
  );
  return all.find((p) => p.status === "awaiting_approval") ?? all[all.length - 1] ?? null;
}

export const STEPPER: { key: string; label: string; statuses: string[] }[] = [
  { key: "detected", label: "Detected", statuses: ["queued"] },
  { key: "investigating", label: "Investigating", statuses: ["investigating"] },
  { key: "awaiting", label: "Awaiting approval", statuses: ["awaiting_approval"] },
  { key: "remediating", label: "Remediating", statuses: ["remediating"] },
  { key: "verifying", label: "Verifying", statuses: ["verifying"] },
  { key: "done", label: "Resolved", statuses: ["resolved", "inconclusive", "closed"] },
];

export function stepperIndex(status: string | null): number {
  const i = STEPPER.findIndex((s) => s.statuses.includes(status ?? ""));
  return i < 0 ? 0 : i;
}

/** Timeline lane for an agent: specialists get their own lane, everything else is orchestrator. */
export function laneOf(agent: string): "orchestrator" | "telemetry" | "changes" {
  return agent === "telemetry" || agent === "changes" ? agent : "orchestrator";
}
