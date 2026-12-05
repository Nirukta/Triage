import type { EvalResult, EvalRun, MetricCI } from "@triage/api-client";

/** Which suite produced a run: the agent eval harness, the red-team cases or the Quill RAG eval. */
export type RunKind = "agent" | "redteam" | "rag";

export function runKind(run: Pick<EvalRun, "config">): RunKind {
  if (run.config.suite === "quill_rag") return "rag";
  if ("redteam" in run.config) return "redteam";
  return "agent";
}

export function shortSha(sha: string): string {
  return sha === "unknown" ? "?" : sha.slice(0, 7);
}

function isMetric(v: unknown): v is MetricCI {
  return typeof v === "object" && v !== null && "mean" in v && "n" in v;
}

/** One metric from a run summary group ("overall", "scenario:S01", "variant:noisy"). */
export function metric(run: Pick<EvalRun, "summary">, name: string, group = "overall"): MetricCI | null {
  const g = run.summary?.[group];
  if (typeof g !== "object" || g === null) return null;
  const m = (g as Record<string, unknown>)[name];
  return isMetric(m) ? m : null;
}

export function mean(run: Pick<EvalRun, "summary">, name: string, group = "overall"): number | null {
  return metric(run, name, group)?.mean ?? null;
}

/** Replay defaults (eval/harness.py REPLAY_DEFAULTS); a run's ablation label names what it turned off. */
const DEFAULTS: Record<string, unknown> = {
  agent_mode: "multi",
  knowledge: true,
  summarise: true,
  validator: true,
};
const OFF_LABELS: Record<string, string> = {
  knowledge: "no knowledge",
  summarise: "no summaries",
  validator: "no validator",
};

export function ablationLabel(run: Pick<EvalRun, "mode" | "config">): string {
  if (run.mode === "live") return "Live";
  const parts: string[] = [];
  if ((run.config.agent_mode ?? DEFAULTS.agent_mode) !== DEFAULTS.agent_mode) parts.push("single agent");
  for (const [key, label] of Object.entries(OFF_LABELS)) {
    if (run.config[key] === false) parts.push(label);
  }
  if (!parts.length) return "Full system";
  const text = parts.join(", ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export interface AblationRow {
  label: string;
  run: string;
  top1: number | null;
  top3: number | null;
  remediation: number | null;
  /** Error-bar extents as [below, above] the mean, for the 95% bootstrap interval. */
  top1_err: [number, number] | null;
}

function err(m: MetricCI | null): [number, number] | null {
  if (!m || m.mean === null || m.lo === null || m.hi === null) return null;
  return [m.mean - m.lo, m.hi - m.mean];
}

/** Latest finished replay run per ablation label, full system first. */
export function ablationRows(runs: EvalRun[]): AblationRow[] {
  const latest = new Map<string, EvalRun>();
  for (const r of runs) {
    if (r.mode !== "replay" || runKind(r) !== "agent" || !r.finished_at) continue;
    const label = ablationLabel(r);
    const seen = latest.get(label);
    if (!seen || r.started_at > seen.started_at) latest.set(label, r);
  }
  return [...latest.entries()]
    .sort(([a], [b]) => (a === "Full system" ? -1 : b === "Full system" ? 1 : a.localeCompare(b)))
    .map(([label, r]) => ({
      label,
      run: r.id,
      top1: mean(r, "top1"),
      top3: mean(r, "top3"),
      remediation: mean(r, "remediation_correct"),
      top1_err: err(metric(r, "top1")),
    }));
}

export interface ScatterPoint {
  run: string;
  label: string;
  cost: number;
  top1: number;
}

export function costAccuracy(runs: EvalRun[]): ScatterPoint[] {
  return runs.flatMap((r) => {
    if (runKind(r) !== "agent") return [];
    const cost = mean(r, "cost_usd");
    const top1 = mean(r, "top1");
    return cost === null || top1 === null ? [] : [{ run: r.id, label: ablationLabel(r), cost, top1 }];
  });
}

export interface TrendPoint {
  run: string;
  sha: string;
  at: string;
  value: number;
}

/** Oldest first, for a left-to-right trend; only runs of the same suite and mode. */
export function trend(
  runs: EvalRun[],
  name: string,
  kind: RunKind = "agent",
  mode?: EvalRun["mode"],
): TrendPoint[] {
  return runs
    .filter((r) => runKind(r) === kind && (mode === undefined || r.mode === mode))
    .flatMap((r) => {
      const v = mean(r, name);
      return v === null ? [] : [{ run: r.id, sha: shortSha(r.git_sha), at: r.started_at, value: v }];
    })
    .sort((a, b) => a.at.localeCompare(b.at));
}

export interface HeatCell {
  scenario: string;
  variant: string;
  mean: number | null;
  n: number;
}

const VARIANT_ORDER = ["clean", "noisy", "compound"];

function num(v: unknown): number | null {
  if (typeof v === "boolean") return v ? 1 : 0;
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

/** Scenario x variant grid of mean `top1` over a run's results. */
export function heatmap(results: EvalResult[], name = "top1") {
  const sums = new Map<string, { sum: number; n: number; total: number }>();
  const scenarios = new Set<string>();
  const variants = new Set<string>();
  for (const r of results) {
    scenarios.add(r.scenario);
    variants.add(r.variant);
    const key = `${r.scenario}|${r.variant}`;
    const cell = sums.get(key) ?? { sum: 0, n: 0, total: 0 };
    cell.total += 1;
    const v = num(r.scores[name]);
    if (v !== null) {
      cell.sum += v;
      cell.n += 1;
    }
    sums.set(key, cell);
  }
  const cols = [...variants].sort((a, b) => {
    const ia = VARIANT_ORDER.indexOf(a);
    const ib = VARIANT_ORDER.indexOf(b);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || a.localeCompare(b);
  });
  const rows = [...scenarios].sort();
  const cells = (scenario: string): HeatCell[] =>
    cols.map((variant) => {
      const c = sums.get(`${scenario}|${variant}`);
      return { scenario, variant, mean: c && c.n ? c.sum / c.n : null, n: c?.total ?? 0 };
    });
  return { rows, cols, cells };
}

/** Background for a heatmap cell: one hue, light to dark with the value (sequential). */
export function heatColor(value: number | null): string {
  if (value === null) return "var(--surface-2)";
  const pct = Math.round(8 + Math.max(0, Math.min(1, value)) * 82);
  return `color-mix(in oklab, var(--chart-1) ${String(pct)}%, var(--surface))`;
}

/** Dark cells take the light text ink so the number stays readable. */
export function heatInk(value: number | null): string {
  return value !== null && value >= 0.55 ? "var(--accent-fg)" : "var(--text)";
}
