import { Button, ErrorState, LoadingRows, Select, Skeleton, useHotkey } from "@triage/ui";
import { createFileRoute, Link } from "@tanstack/react-router";
import { FileText, Pause, Play, Radio } from "lucide-react";
import { lazy, Suspense, useCallback, useEffect, useState } from "react";

import { hasRole, useMe } from "../api";
import { ActionBar } from "../features/incident/ActionBar";
import { EvidencePanel } from "../features/incident/EvidencePanel";
import { IncidentHeader } from "../features/incident/Header";
import { HypothesisList } from "../features/incident/Hypotheses";
import { currentProposal, sortedHypotheses } from "../features/incident/reducer";
import { Timeline } from "../features/incident/Timeline";
import { useLiveIncident } from "../features/incident/useLiveIncident";

// React Flow loads only on this route.
const AgentGraph = lazy(() => import("../features/incident/AgentGraph"));

export const Route = createFileRoute("/incidents/$id/")({
  validateSearch: (s: Record<string, unknown>): { replay?: boolean } => ({
    replay: s.replay === true || s.replay === "true" || s.replay === 1 ? true : undefined,
  }),
  component: IncidentPage,
});

function IncidentPage() {
  const { id } = Route.useParams();
  const { replay = false } = Route.useSearch();
  const me = useMe();
  const { incident, state, streamStatus, replay: player } = useLiveIncident(id, replay);
  const [focused, setFocused] = useState(0);
  const [evidenceId, setEvidenceId] = useState<string | null>(null);
  const { active, refuted } = sortedHypotheses(state);

  // Live: new hypotheses and proposals reference evidence rows; refresh the detail when they land.
  const hypothesisCount = Object.keys(state.hypotheses).length;
  const { refetch } = incident;
  const started = state.lastSeq > 0;
  useEffect(() => {
    if (!replay && started) void refetch();
  }, [replay, started, hypothesisCount, state.statusSeq, refetch]);

  useHotkey(
    "j",
    useCallback(() => {
      setFocused((f) => Math.min(f + 1, Math.max(0, active.length - 1)));
    }, [active.length]),
  );
  useHotkey(
    "k",
    useCallback(() => {
      setFocused((f) => Math.max(0, f - 1));
    }, []),
  );
  useEffect(() => {
    document
      .querySelector(`[data-hypothesis="${active[focused]?.id ?? ""}"]`)
      ?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [focused, active]);

  if (incident.isPending) return <LoadingRows rows={8} />;
  if (incident.isError) return <ErrorState error={incident.error} onRetry={() => void incident.refetch()} />;
  const inc = state.incident ?? incident.data;
  const proposal = currentProposal(state);
  const execution = proposal
    ? (inc.executions.filter((x) => x.proposal_id === proposal.id).at(-1) ?? null)
    : null;
  const verification = [...state.steps].reverse().find((s) => s.step_type === "verification")
    ?.content.verdict;
  const evidence = inc.evidence;

  return (
    <div>
      <IncidentHeader incident={inc} status={state.status} tokens={state.tokens} replay={replay} />
      <div className="mb-3 flex flex-wrap items-center gap-2 text-xs">
        {replay ? (
          <ReplayControls player={player} />
        ) : (
          <span className="inline-flex items-center gap-1 text-text-muted" role="status">
            <Radio
              className={
                streamStatus === "open" ? "size-3.5 text-status-resolved" : "size-3.5 text-sev-warning"
              }
            />
            {streamStatus === "open"
              ? "Live"
              : streamStatus === "connecting"
                ? "Reconnecting..."
                : "Not live"}
          </span>
        )}
        <div className="ml-auto flex gap-2">
          {inc.has_postmortem && (
            <Button asChild variant="outline" size="sm">
              <Link to="/incidents/$id/postmortem" params={{ id: inc.id }}>
                <FileText className="size-4" /> Postmortem
              </Link>
            </Button>
          )}
        </div>
      </div>
      <div className="grid gap-4 xl:grid-cols-[3fr_4fr_3fr]">
        <section aria-label="Agents and timeline" className="min-w-0 space-y-3">
          <Suspense fallback={<Skeleton className="h-56 w-full" />}>
            <AgentGraph
              activeAgent={state.activeAgent}
              handoff={state.lastHandoff}
              showExecutor={proposal !== null}
              singleAgent={inc.agent_mode === "single"}
            />
          </Suspense>
          <Timeline steps={state.steps} />
        </section>
        <section aria-label="Hypotheses" className="min-w-0">
          <h2 className="mb-2 text-sm font-medium">Hypotheses</h2>
          <HypothesisList
            active={active}
            refuted={refuted}
            evidence={evidence}
            focused={focused}
            selectedEvidence={evidenceId}
            onSelectEvidence={setEvidenceId}
          />
          {state.incident?.decision?.suspicious_content &&
            state.incident.decision.suspicious_content.length > 0 && (
              <div
                role="note"
                className="mt-3 rounded-lg border border-sev-warning/50 bg-sev-warning/10 p-3 text-xs"
              >
                <p className="font-medium">Suspicious content in telemetry was ignored:</p>
                <ul className="mt-1 list-disc pl-4">
                  {state.incident.decision.suspicious_content.map((s) => (
                    <li key={s}>{s}</li>
                  ))}
                </ul>
              </div>
            )}
        </section>
        <section aria-label="Evidence" className="min-w-0">
          <h2 className="mb-2 text-sm font-medium">Evidence</h2>
          <EvidencePanel evidenceId={evidenceId} incident={inc} />
        </section>
      </div>
      {proposal && (
        <ActionBar
          incidentId={inc.id}
          proposal={proposal}
          decision={inc.decision}
          execution={execution}
          verification={typeof verification === "string" ? verification : null}
          canApprove={hasRole(me.data, "approver")}
          replay={replay}
        />
      )}
    </div>
  );
}

function ReplayControls({ player }: { player: ReturnType<typeof useLiveIncident>["replay"] }) {
  if (player.loading) return <Skeleton className="h-8 w-80" />;
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Button
        variant="outline"
        size="icon"
        className="size-8"
        aria-label={player.playing ? "Pause replay" : "Play replay"}
        onClick={() => {
          player.setPlaying(!player.playing);
        }}
      >
        {player.playing ? <Pause className="size-4" /> : <Play className="size-4" />}
      </Button>
      <input
        type="range"
        aria-label="Replay position"
        min={0}
        max={player.total}
        value={player.position}
        onChange={(e) => {
          player.setPosition(Number(e.target.value));
        }}
        className="w-48 accent-[var(--accent)]"
      />
      <span className="tabular-nums text-text-muted">
        {player.position}/{player.total}
      </span>
      <Select
        aria-label="Replay speed"
        className="h-8 w-20"
        value={String(player.speed)}
        options={[1, 2, 4].map((s) => ({ value: String(s), label: `${String(s)}x` }))}
        onChange={(e) => {
          player.setSpeed(Number(e.target.value));
        }}
      />
    </div>
  );
}
