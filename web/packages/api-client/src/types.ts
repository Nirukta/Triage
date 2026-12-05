/**
 * Response types. Quill's come from the generated OpenAPI client (`quill.ts`); most Triage
 * endpoints return plain dicts, so their shapes are written here to match
 * `app/triage/api/service.py` and `app/triage/events.py`.
 */
import type { components as QuillComponents } from "./quill";

// ------------------------------------------------------------------ Quill
type Q = QuillComponents["schemas"];
export type QuillDocument = Q["Document"];
export type DocumentList = Q["DocumentList"];
export type DocumentStatus = QuillDocument["status"];
export type Conversation = Q["Conversation"];
export type Citation = Q["Citation"];
export type QuillMessage = Q["Message"];
export type Usage = Q["Usage"];

export interface Me {
  id: string | null;
  github_login: string | null;
  role: "viewer" | "approver" | "admin" | null;
  demo_mode: boolean;
  email?: string | null;
}

export interface ChatDone {
  message_id?: string;
  citations?: Citation[];
  tokens_in: number;
  tokens_out: number;
  latency_ms: number;
  ttft_ms?: number | null;
  retrieval_top_score?: number | null;
  cache_hit?: boolean;
}

// ------------------------------------------------------------------ Triage
export type IncidentStatus =
  | "queued"
  | "investigating"
  | "awaiting_approval"
  | "remediating"
  | "verifying"
  | "resolved"
  | "inconclusive"
  | "closed";
export type Severity = "critical" | "warning" | "info";

export interface RankedHypothesis {
  id?: string;
  statement: string;
  category?: string;
  component?: string | null;
  change_ref?: string | null;
  confidence?: number;
  status?: string;
  evidence_ids?: string[];
}

export interface Decision {
  summary?: string;
  ranked?: RankedHypothesis[];
  suspicious_content?: string[];
  [key: string]: unknown;
}

export interface Incident {
  id: string;
  human_id: string;
  title: string;
  severity: Severity;
  status: IncidentStatus;
  service: string | null;
  opened_at: string;
  diagnosed_at: string | null;
  resolved_at: string | null;
  triage_version: string;
  agent_mode: string;
  prompt_versions: Record<string, unknown>;
  tokens_used: number;
  cost_usd: number;
  decision: Decision | null;
  top_root_cause: string | null;
  ttd_s: number | null;
  eval_run_id: string | null;
  is_replay_seed: boolean;
}

export interface Page<T> {
  items: T[];
  next_cursor?: string | null;
}

export interface Hypothesis {
  id: string;
  statement: string;
  category: string;
  status: "open" | "supported" | "refuted";
  confidence: number;
  round: number;
  evidence_ids: string[];
  updated_at: string | null;
  component?: string | null;
  change_ref?: string | null;
  reason?: string | null;
}

/** `metrics`, `logs`, `traces`, `git`, `config` or `anomaly` (other values render as JSON). */
export type EvidenceSource = string;

export interface EvidenceItem {
  id: string;
  source: EvidenceSource;
  tool: string;
  query: unknown;
  finding: string;
  link: string | null;
  window: [string | null, string | null] | null;
  suspicious: boolean;
  created_at: string | null;
  summary: Record<string, unknown> | null;
  full_result?: unknown;
  incident_id?: string;
}

export interface Proposal {
  id: string;
  action: string;
  params: Record<string, unknown>;
  hash: string;
  hash_short: string;
  /** `low`, `medium` or `high`. */
  risk: string;
  rationale: string;
  /** How to undo the action (an action dict), when there is one. */
  undo: unknown;
  policy: { allowed: boolean; reasons: string[] };
  status: string;
  created_at: string | null;
  expires_at: string | null;
}

export interface Approval {
  id: string;
  proposal_id: string;
  user: string;
  channel: string;
  decision: "approve" | "reject";
  reason: string | null;
  decided_at: string | null;
}

export interface Execution {
  id: string;
  proposal_id: string;
  dry_run: boolean;
  result: Record<string, unknown> | null;
  status: "running" | "succeeded" | "failed";
  started_at: string | null;
  finished_at: string | null;
}

export interface Alert {
  id: string;
  source: string;
  name: string;
  labels: Record<string, string>;
  starts_at: string | null;
  stale: boolean;
}

export interface IncidentDetail extends Incident {
  alerts: Alert[];
  hypotheses: Hypothesis[];
  evidence: EvidenceItem[];
  proposals: Proposal[];
  approvals: Approval[];
  executions: Execution[];
  has_postmortem: boolean;
  trace_id: string;
}

export type Agent = "orchestrator" | "telemetry" | "changes" | "single" | "executor" | "system";

export interface StepEvent {
  seq: number;
  incident_id: string;
  /** An `Agent`, or another name from older recordings. */
  agent: string;
  step_type: string;
  content: Record<string, unknown>;
  tokens: number;
  latency_ms: number;
  trace_id: string | null;
  at: string;
  event?: string;
}

export interface Postmortem {
  incident_id: string;
  markdown: string;
  reviewed_by: string | null;
  reviewed_at: string | null;
  updated_at: string | null;
}

export interface Overview {
  open_incidents: number;
  mttd_s: number | null;
  mttr_s: number | null;
  cost_usd_7d: number;
  incidents_7d: number;
  latest_eval: { run_id: string | null; top1: number | null; finished_at: string | null } | null;
}

export interface KnowledgeItem {
  id: string;
  kind: "runbook" | "incident" | "architecture";
  title: string;
  text_excerpt?: string;
  text?: string;
  payload: Record<string, unknown>;
  created_at: string;
  retrieved_by?: { id: string; human_id: string; title: string }[];
}

export interface MetricCI {
  mean: number | null;
  lo: number | null;
  hi: number | null;
  n: number;
}

/**
 * Agent and RAG runs: `{group: {metric: MetricCI}}` with groups "overall", "scenario:S01",
 * "variant:noisy". Red-team runs: `{cases: [...]}`. Read it through a shape check.
 */
export type EvalSummary = Record<string, unknown>;

export interface EvalRun {
  id: string;
  mode: "replay" | "live";
  config: Record<string, unknown>;
  git_sha: string;
  started_at: string;
  finished_at: string | null;
  summary: EvalSummary | null;
}

export interface EvalResult {
  id: string;
  scenario: string;
  variant: string;
  repeat: number;
  incident_id: string | null;
  scores: Record<string, unknown>;
  judge: Record<string, unknown> | null;
  human_label: string | null;
}

export interface EvalRunDetail extends EvalRun {
  results: EvalResult[];
}

export interface ChaosStatus {
  connected: boolean;
  active: unknown;
  [key: string]: unknown;
}

export interface TriageSettings {
  kill_switch: boolean;
  budgets: Record<string, number>;
}

/** `/api/settings/integrations`: which integrations are configured, plus agent switches. */
export type Integrations = Record<string, boolean | string>;

export interface TriageUser {
  id: string;
  github_login: string;
  email: string | null;
  role: "viewer" | "approver" | "admin";
  slack_user_id: string | null;
  created_at: string;
}
