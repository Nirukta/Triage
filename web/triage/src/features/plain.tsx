/** Plain-language text shared by Triage pages: the investigation steps and connection names. */
import type { Step } from "@triage/ui";
import { CheckCircle2, Search, ShieldCheck, Siren, Wrench } from "lucide-react";

/** The five steps of an incident; `app` names the watched app once the user has picked one. */
export function incidentSteps(app = "an app"): Step[] {
  const it = app === "an app" ? "the app" : app;
  return [
    {
      title: "Detect",
      icon: <Siren className="size-4" />,
      text: `An alert or the anomaly detector notices ${app} misbehaving and opens an incident.`,
    },
    {
      title: "Investigate",
      icon: <Search className="size-4" />,
      text: "AI agents read metrics, logs, traces and recent changes, then rank likely causes with evidence.",
    },
    {
      title: "Propose a fix",
      icon: <Wrench className="size-4" />,
      text: "Triage suggests one safe action, such as rolling back a deploy, and checks it against safety rules.",
    },
    {
      title: "You approve",
      icon: <ShieldCheck className="size-4" />,
      text: "Nothing changes until a person approves the fix, here or in Slack.",
    },
    {
      title: "Fix and verify",
      icon: <CheckCircle2 className="size-4" />,
      text: `A non-AI executor applies the fix, Triage checks that ${it} recovered and writes a postmortem.`,
    },
  ];
}

export const INCIDENT_STEPS = incidentSteps();

/** Which step an incident in this state has reached (index into INCIDENT_STEPS). */
export function stepOf(status: string): number {
  switch (status) {
    case "queued":
    case "investigating":
      return 1;
    case "awaiting_approval":
      return 3;
    case "remediating":
    case "verifying":
      return 4;
    case "resolved":
    case "closed":
      return 5;
    default:
      return 1;
  }
}

/** What each status means for the person looking at it. */
export const STATUS_HELP: Record<string, string> = {
  queued: "Waiting for a free investigation slot.",
  investigating: "Agents are gathering evidence right now.",
  awaiting_approval: "A fix is ready and waits for a person to approve or reject it.",
  remediating: "The approved fix is being applied.",
  verifying: "Checking that the app has recovered.",
  resolved: "Fixed and verified.",
  inconclusive: "No cause was confirmed; read the evidence for leads.",
  closed: "Closed without further action.",
};

export const CONNECTIONS: Record<string, { label: string; help: string }> = {
  grafana_alerts: { label: "Grafana alerts", help: "Alert rules that open incidents." },
  prometheus: { label: "Metrics", help: "Request rates, errors and latency (Prometheus)." },
  loki: { label: "Logs", help: "Application logs (Loki)." },
  tempo: { label: "Traces", help: "Request traces (Tempo)." },
  github: { label: "GitHub", help: "Recent commits and deploys, read only." },
  slack: { label: "Slack", help: "Incident threads and approve or reject buttons." },
  knowledge_enabled: { label: "Runbook memory", help: "Agents recall runbooks and past incidents." },
  validator_enabled: { label: "Evidence check", help: "Every claim must cite evidence the agents found." },
  summarise_enabled: {
    label: "Summaries",
    help: "Large tool results are summarised before the AI reads them.",
  },
  agent_mode: {
    label: "Agent mode",
    help: "Several specialist agents (multi) or one general agent (single).",
  },
};

export function connectionLabel(key: string): string {
  return CONNECTIONS[key]?.label ?? key.replace(/_/g, " ");
}

/** A readable preview of a knowledge item: what it affects and its first symptoms. */
export function cleanExcerpt(text: string, title: string): { component: string | null; preview: string } {
  let out = text
    .replace(/`([^`]*)`/g, "$1")
    .replace(/#{1,6}\s*/g, "")
    .replace(/\*\*?([^*]+)\*\*?/g, "$1")
    .replace(/(^|\s)-\s+/g, "$1")
    .replace(/\s+/g, " ")
    .trim();
  if (out.toLowerCase().startsWith(title.toLowerCase())) out = out.slice(title.length).trim();
  const component = /Component:\s*([^.]+)\./i.exec(out)?.[1]?.trim() ?? null;
  const symptoms = /\bSymptoms\b\s*(.*)$/i.exec(out)?.[1];
  const preview = (
    symptoms ?? out.replace(/Component:\s*[^.]+\.\s*/i, "").replace(/Symptom family:\s*[^.]+\.\s*/i, "")
  ).trim();
  return { component, preview };
}
