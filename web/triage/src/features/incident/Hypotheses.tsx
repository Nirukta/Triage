/** Centre column: hypothesis cards sorted by confidence; refuted ones collapse into "Ruled out". */
import type { EvidenceItem, Hypothesis } from "@triage/api-client";
import { Badge, cn, EmptyState, StatusBadge } from "@triage/ui";
import { Lightbulb } from "lucide-react";

export function HypothesisList({
  active,
  refuted,
  evidence,
  focused,
  selectedEvidence,
  onSelectEvidence,
}: {
  active: Hypothesis[];
  refuted: Hypothesis[];
  evidence: EvidenceItem[];
  focused: number;
  selectedEvidence: string | null;
  onSelectEvidence: (id: string) => void;
}) {
  const byId = new Map(evidence.map((e) => [e.id, e]));
  if (active.length === 0 && refuted.length === 0) {
    return (
      <EmptyState
        icon={<Lightbulb className="size-8" />}
        title="No hypotheses yet"
        description="They appear as the orchestrator plans."
      />
    );
  }
  return (
    <div className="space-y-3">
      {active.map((h, i) => (
        <HypothesisCard
          key={h.id}
          h={h}
          focused={i === focused}
          byId={byId}
          selectedEvidence={selectedEvidence}
          onSelectEvidence={onSelectEvidence}
        />
      ))}
      {refuted.length > 0 && (
        <details className="rounded-lg border border-border p-3">
          <summary className="cursor-pointer text-sm text-text-muted">Ruled out ({refuted.length})</summary>
          <div className="mt-3 space-y-3">
            {refuted.map((h) => (
              <HypothesisCard
                key={h.id}
                h={h}
                focused={false}
                byId={byId}
                selectedEvidence={selectedEvidence}
                onSelectEvidence={onSelectEvidence}
              />
            ))}
          </div>
        </details>
      )}
    </div>
  );
}

function HypothesisCard({
  h,
  focused,
  byId,
  selectedEvidence,
  onSelectEvidence,
}: {
  h: Hypothesis;
  focused: boolean;
  byId: Map<string, EvidenceItem>;
  selectedEvidence: string | null;
  onSelectEvidence: (id: string) => void;
}) {
  const pct = Math.round(h.confidence * 100);
  return (
    <article
      aria-current={focused ? "true" : undefined}
      data-hypothesis={h.id}
      className={cn(
        "rounded-lg border bg-surface p-3",
        focused ? "border-accent ring-1 ring-accent" : "border-border",
        h.status === "refuted" && "opacity-75",
      )}
    >
      <div className="flex items-start justify-between gap-2">
        <p className="text-sm font-medium">{h.statement}</p>
        <StatusBadge status={h.status} />
      </div>
      <div className="mt-2 flex flex-wrap gap-1 text-xs">
        <Badge tone="accent">{h.category.replace(/_/g, " ")}</Badge>
        {h.component && <Badge>{h.component}</Badge>}
        {h.change_ref && <Badge className="font-mono">{h.change_ref}</Badge>}
      </div>
      <div className="mt-3 flex items-center gap-2">
        <div
          className="h-2 flex-1 overflow-hidden rounded-full bg-surface-2"
          role="meter"
          aria-valuenow={pct}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-label="Confidence"
        >
          <div
            className="h-full rounded-full bg-accent transition-[width] duration-700"
            style={{ width: `${String(pct)}%` }}
          />
        </div>
        <span className="w-10 text-right text-xs tabular-nums">{pct}%</span>
      </div>
      {h.reason && <p className="mt-2 text-xs text-text-muted">{h.reason}</p>}
      {h.evidence_ids.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-1">
          {h.evidence_ids.map((id) => {
            const e = byId.get(id);
            return (
              <button
                key={id}
                type="button"
                aria-pressed={selectedEvidence === id}
                onClick={() => {
                  onSelectEvidence(id);
                }}
                title={e?.finding}
                className={cn(
                  "rounded-full border px-2 py-0.5 text-xs",
                  selectedEvidence === id
                    ? "border-accent bg-accent/10 text-accent"
                    : "border-border text-text-muted hover:text-text",
                )}
              >
                {e
                  ? `${e.source}: ${e.finding.slice(0, 40)}${e.finding.length > 40 ? "…" : ""}`
                  : id.slice(0, 8)}
              </button>
            );
          })}
        </div>
      )}
    </article>
  );
}
