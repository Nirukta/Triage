/** One-line descriptions of agent steps for the timeline (pure, tested). */
import type { StepEvent } from "@triage/api-client";

type Obj = Record<string, unknown>;
const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
const clip = (s: string, n = 140) => (s.length > n ? `${s.slice(0, n - 1)}…` : s);

function args(v: unknown): string {
  if (!isObj(v)) return "";
  return Object.entries(v)
    .slice(0, 3)
    .map(([k, x]) => `${k}=${typeof x === "string" ? x : JSON.stringify(x)}`)
    .join(", ");
}

export function describeStep(step: StepEvent): string {
  const c = step.content;
  switch (step.step_type) {
    case "node_start":
      return `Started ${typeof c.node === "string" ? c.node : "step"}`;
    case "node_end":
      return `Finished ${typeof c.node === "string" ? c.node : "step"}`;
    case "thought":
      return clip(typeof c.text === "string" ? c.text : "Thinking");
    case "tool_call":
      return clip(`${typeof c.tool === "string" ? c.tool : "tool"}(${args(c.args)})`);
    case "tool_result": {
      const tool = typeof c.tool === "string" ? c.tool : "tool";
      if (isObj(c.error))
        return `${tool} failed: ${typeof c.error.code === "string" ? c.error.code : "error"}`;
      return `${tool} returned${typeof c.evidence_id === "string" ? " evidence" : ""}`;
    }
    case "message": {
      if (isObj(c.task)) return clip(`Task for ${String(c.task.agent)}: ${String(c.task.goal)}`);
      if (isObj(c.report)) {
        const n = typeof c.report.findings === "number" ? c.report.findings : 0;
        return `Report: ${String(n)} finding${n === 1 ? "" : "s"}`;
      }
      if (isObj(c.decision))
        return clip(
          `Decision: ${typeof c.decision.summary === "string" ? c.decision.summary : String(c.decision.outcome)}`,
        );
      if (isObj(c.validator))
        return c.validator.ok === true ? "Validator: grounded" : "Validator: not grounded";
      return clip(typeof c.text === "string" ? c.text : "Message");
    }
    case "hypothesis":
      return clip(
        `Hypothesis (${typeof c.confidence === "number" ? c.confidence.toFixed(2) : "?"}): ${String(c.statement)}`,
      );
    case "status":
      return `Status: ${String(c.status).replace(/_/g, " ")}`;
    case "proposal":
      return clip(
        `Proposed ${String(c.action)}${isObj(c.params) && Object.keys(c.params).length ? ` (${args(c.params)})` : ""}`,
      );
    case "approval":
      return `${String(c.decision)} by ${typeof c.by === "string" ? c.by : "approver"}${typeof c.channel === "string" ? ` via ${c.channel}` : ""}`;
    case "action":
      return clip(
        `Action ${typeof c.status === "string" ? c.status : "ran"}${typeof c.detail === "string" ? `: ${c.detail}` : ""}`,
      );
    case "verification":
      return clip(
        `Verification: ${String(c.verdict).replace(/_/g, " ")}${typeof c.reason === "string" ? ` (${c.reason})` : ""}`,
      );
    case "error":
      return clip(`Error: ${typeof c.message === "string" ? c.message : JSON.stringify(c)}`);
    default:
      return step.step_type;
  }
}
