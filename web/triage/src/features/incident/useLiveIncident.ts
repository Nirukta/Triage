/**
 * Feeds `incidentReducer` from the live stream, or in replay mode from `/steps` on timers that
 * follow the recorded timestamps (speed 1x/2x/4x, scrubber position = number of events applied).
 */
import { type IncidentDetail, type StepEvent, useEventStream } from "@triage/api-client";
import { useEffect, useMemo, useReducer, useRef, useState } from "react";

import { API, client, useIncident, useSteps } from "../../api";
import { incidentReducer, initialLiveState, stepToEvent } from "./reducer";

/** Longest pause between replayed events, so long agent waits do not stall the demo. */
export const MAX_GAP_MS = 4000;

export function replayDelays(steps: StepEvent[], speed: number): number[] {
  return steps.map((s, i) => {
    const prev = steps[i - 1];
    if (!prev) return 0;
    const gap = Date.parse(s.at) - Date.parse(prev.at);
    return Math.min(MAX_GAP_MS, Math.max(0, gap)) / speed;
  });
}

/** The incident as it was when opened: replay rebuilds everything else from the steps. */
export function atStart(incident: IncidentDetail): IncidentDetail {
  return {
    ...incident,
    hypotheses: [],
    proposals: [],
    approvals: [],
    executions: [],
    status: "queued",
    decision: null,
  };
}

export function useLiveIncident(id: string, replay: boolean) {
  const incident = useIncident(id);
  const [state, dispatch] = useReducer(incidentReducer, initialLiveState);

  useEffect(() => {
    if (incident.data) dispatch({ type: "init", incident: replay ? atStart(incident.data) : incident.data });
  }, [incident.data, replay]);

  // ---------------------------------------------------------------- live
  const { status: streamStatus } = useEventStream(client, replay ? null : `${API}/incidents/${id}/stream`, {
    enabled: !replay,
    onEvent: (event, data) => {
      dispatch({ type: "event", event, data });
    },
  });

  // ---------------------------------------------------------------- replay
  const steps = useSteps(id, replay);
  const [speed, setSpeed] = useState(1);
  const [position, setPosition] = useState(0);
  const [playing, setPlaying] = useState(true);
  const applied = useRef(0);
  const all = useMemo(() => steps.data ?? [], [steps.data]);
  const delays = useMemo(() => replayDelays(all, speed), [all, speed]);

  // Apply events up to `position` (rebuilding from scratch when scrubbing backwards).
  useEffect(() => {
    if (!replay || !incident.data) return;
    if (position < applied.current) {
      dispatch({ type: "reset" });
      dispatch({ type: "init", incident: atStart(incident.data) });
      applied.current = 0;
    }
    for (let i = applied.current; i < position && i < all.length; i++) {
      const item = all[i];
      if (item) dispatch({ type: "event", ...stepToEvent(item) });
    }
    applied.current = Math.min(position, all.length);
  }, [replay, position, all, incident.data]);

  useEffect(() => {
    if (!replay || !playing || position >= all.length) return;
    const t = setTimeout(() => {
      setPosition((p) => p + 1);
    }, delays[position] ?? 0);
    return () => {
      clearTimeout(t);
    };
  }, [replay, playing, position, all.length, delays]);

  return {
    incident,
    state,
    streamStatus,
    replay: {
      loading: steps.isPending && replay,
      total: all.length,
      position,
      setPosition,
      speed,
      setSpeed,
      playing,
      setPlaying,
    },
  };
}
