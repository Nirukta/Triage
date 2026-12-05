/** React Flow graph of the agents (lazy-loaded): active node pulses, hand-offs animate for 1.5 s. */
import "@xyflow/react/dist/style.css";

import { Background, type Edge, type Node, ReactFlow } from "@xyflow/react";
import { useEffect, useMemo, useState } from "react";

export const HANDOFF_MS = 1500;

export default function AgentGraph({
  activeAgent,
  handoff,
  showExecutor,
  singleAgent,
}: {
  activeAgent: string | null;
  handoff: { from: string; to: string; seq: number } | null;
  showExecutor: boolean;
  singleAgent: boolean;
}) {
  const [animated, setAnimated] = useState<string | null>(null);
  useEffect(() => {
    if (!handoff) return;
    const id = `${handoff.from}-${handoff.to}`;
    const show = setTimeout(() => {
      setAnimated(id);
    }, 0);
    const hide = setTimeout(() => {
      setAnimated(null);
    }, HANDOFF_MS);
    return () => {
      clearTimeout(show);
      clearTimeout(hide);
    };
  }, [handoff]);

  const { nodes, edges } = useMemo(() => {
    const style = (agent: string) => ({
      border: `2px solid ${activeAgent === agent || (agent === "orchestrator" && activeAgent === "single") ? "var(--accent)" : "var(--border)"}`,
      background: "var(--surface)",
      color: "var(--text)",
      borderRadius: 8,
      fontSize: 12,
      width: 120,
      padding: 6,
    });
    const cls = (agent: string) =>
      activeAgent === agent || (agent === "orchestrator" && activeAgent === "single") ? "animate-pulse" : "";
    const n: Node[] = [
      {
        id: "orchestrator",
        position: { x: 70, y: 0 },
        data: { label: singleAgent ? "agent" : "orchestrator" },
        style: style("orchestrator"),
        className: cls("orchestrator"),
      },
    ];
    const e: Edge[] = [];
    if (!singleAgent) {
      n.push(
        {
          id: "telemetry",
          position: { x: 0, y: 90 },
          data: { label: "telemetry" },
          style: style("telemetry"),
          className: cls("telemetry"),
        },
        {
          id: "changes",
          position: { x: 140, y: 90 },
          data: { label: "changes" },
          style: style("changes"),
          className: cls("changes"),
        },
      );
      for (const to of ["telemetry", "changes"]) {
        const live = animated === `orchestrator-${to}` || animated === `${to}-orchestrator`;
        e.push({
          id: `orchestrator-${to}`,
          source: "orchestrator",
          target: to,
          animated: live,
          style: { stroke: live ? "var(--accent)" : "var(--border)" },
        });
      }
    }
    if (showExecutor) {
      n.push({
        id: "executor",
        position: { x: 70, y: singleAgent ? 90 : 180 },
        data: { label: "executor" },
        style: style("executor"),
        className: cls("executor"),
      });
      e.push({
        id: "orchestrator-executor",
        source: "orchestrator",
        target: "executor",
        style: { stroke: "var(--border)", strokeDasharray: "4 4" },
      });
    }
    return { nodes: n, edges: e };
  }, [activeAgent, animated, showExecutor, singleAgent]);

  return (
    <div className="h-56 rounded-lg border border-border" aria-label="Agent graph" role="img">
      <ReactFlow
        nodes={nodes}
        edges={edges}
        fitView
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={false}
        zoomOnScroll={false}
        panOnDrag={false}
        proOptions={{ hideAttribution: true }}
      >
        <Background gap={16} color="var(--border)" />
      </ReactFlow>
    </div>
  );
}
