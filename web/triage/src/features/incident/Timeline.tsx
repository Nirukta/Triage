/** Three-lane timeline (orchestrator, telemetry, changes); rows expand to their full content. */
import type { StepEvent } from "@triage/api-client";
import { cn, JsonViewer } from "@triage/ui";
import {
  AlertCircle,
  Brain,
  CheckCircle2,
  ChevronRight,
  CircleDot,
  Flag,
  Gavel,
  type LucideIcon,
  MessageSquare,
  Play,
  Square,
  Wrench,
} from "lucide-react";
import { useState } from "react";

import { describeStep } from "./describe";
import { laneOf } from "./reducer";

const ICON: Record<string, LucideIcon> = {
  node_start: Play,
  node_end: Square,
  thought: Brain,
  tool_call: Wrench,
  tool_result: CheckCircle2,
  message: MessageSquare,
  hypothesis: CircleDot,
  status: Flag,
  proposal: Gavel,
  approval: Gavel,
  action: Play,
  verification: CheckCircle2,
  error: AlertCircle,
};

const LANES = ["orchestrator", "telemetry", "changes"] as const;
const LANE_CLASS: Record<(typeof LANES)[number], string> = {
  orchestrator: "border-l-chart-1",
  telemetry: "border-l-chart-2",
  changes: "border-l-chart-3",
};

const GRAFANA_URL = (import.meta.env.VITE_GRAFANA_URL as string | undefined) ?? "";

function traceUrl(traceId: string): string | null {
  if (!GRAFANA_URL) return null;
  const left = JSON.stringify({ datasource: "tempo", queries: [{ queryType: "traceql", query: traceId }] });
  return `${GRAFANA_URL.replace(/\/$/, "")}/explore?left=${encodeURIComponent(left)}`;
}

export function Timeline({ steps, quiet = true }: { steps: StepEvent[]; quiet?: boolean }) {
  const [lane, setLane] = useState<"all" | (typeof LANES)[number]>("all");
  const visible = steps.filter(
    (s) =>
      (lane === "all" || laneOf(s.agent) === lane) &&
      (!quiet || (s.step_type !== "node_end" && s.step_type !== "status")),
  );
  return (
    <div>
      <div className="mb-2 flex gap-1 text-xs" role="group" aria-label="Lane">
        {(["all", ...LANES] as const).map((l) => (
          <button
            key={l}
            type="button"
            aria-pressed={lane === l}
            onClick={() => {
              setLane(l);
            }}
            className={cn(
              "rounded-full border border-border px-2 py-0.5",
              lane === l ? "bg-surface-2 text-text" : "text-text-muted",
            )}
          >
            {l}
          </button>
        ))}
      </div>
      <ol className="space-y-1" aria-label="Agent steps">
        {visible.length === 0 && <li className="text-sm text-text-muted">No steps yet.</li>}
        {visible.map((s) => (
          <StepRow key={s.seq} step={s} />
        ))}
      </ol>
    </div>
  );
}

function StepRow({ step }: { step: StepEvent }) {
  const [open, setOpen] = useState(false);
  const Icon = ICON[step.step_type] ?? CircleDot;
  const lane = laneOf(step.agent);
  const url = step.trace_id ? traceUrl(step.trace_id) : null;
  return (
    <li
      className={cn(
        "rounded-md border border-l-4 border-border bg-bg",
        LANE_CLASS[lane],
        step.step_type === "error" && "border-l-sev-critical",
      )}
    >
      <button
        type="button"
        aria-expanded={open}
        onClick={() => {
          setOpen((o) => !o);
        }}
        className="flex w-full items-start gap-2 px-2 py-1.5 text-left text-xs"
      >
        <ChevronRight
          className={cn("mt-0.5 size-3 shrink-0 text-text-muted transition-transform", open && "rotate-90")}
        />
        <Icon className="mt-0.5 size-3.5 shrink-0 text-text-muted" aria-hidden />
        <span className="flex-1 break-words">
          <span className="text-text-muted">{step.agent} · </span>
          {describeStep(step)}
        </span>
        <span className="shrink-0 text-text-muted tabular-nums">
          {step.latency_ms ? `${String(step.latency_ms)} ms` : ""}
          {step.tokens ? ` · ${String(step.tokens)} tok` : ""}
        </span>
      </button>
      {open && (
        <div className="space-y-2 border-t border-border p-2">
          <JsonViewer value={step.content} className="max-h-64" />
          <div className="flex gap-3 text-xs text-text-muted">
            <span>#{step.seq}</span>
            <time dateTime={step.at}>{new Date(step.at).toLocaleTimeString()}</time>
            {url && (
              <a href={url} target="_blank" rel="noreferrer noopener" className="text-accent underline">
                Open trace
              </a>
            )}
            {!url && step.trace_id && <code title="Trace id">{step.trace_id.slice(0, 16)}</code>}
          </div>
        </div>
      )}
    </li>
  );
}
