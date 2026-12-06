/** Sticky action bar: appears with a proposal; Approve (confirm) and Reject (reason ≥ 10 chars). */
import type { Decision, Execution, Proposal } from "@triage/api-client";
import { Badge, Button, ConfirmDialog, Label, StatusBadge, Textarea, toast, useHotkey } from "@triage/ui";
import { ShieldCheck, ShieldX } from "lucide-react";
import { useCallback, useState } from "react";

import { useDecide } from "../../api";

export const MIN_REASON = 10;

export function ActionBar({
  incidentId,
  proposal,
  decision,
  execution,
  verification,
  canApprove,
  replay,
}: {
  incidentId: string;
  proposal: Proposal;
  decision: Decision | null;
  execution: Execution | null;
  verification: string | null;
  canApprove: boolean;
  replay: boolean;
}) {
  const [approving, setApproving] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const [reason, setReason] = useState("");
  const decide = useDecide(incidentId);
  const waiting = proposal.status === "awaiting_approval" && !replay;
  const allowed = waiting && canApprove;

  useHotkey(
    "a",
    useCallback(() => {
      if (allowed) setApproving(true);
    }, [allowed]),
  );
  useHotkey(
    "r",
    useCallback(() => {
      if (allowed) setRejecting(true);
    }, [allowed]),
  );

  const submit = async (kind: "approve" | "reject") => {
    try {
      await decide.mutateAsync({
        decision: kind,
        proposal_id: proposal.id,
        proposal_hash: proposal.hash,
        ...(kind === "reject" ? { reason: reason.trim() } : {}),
      });
      toast({
        title: kind === "approve" ? "Approved: the executor will run the action" : "Rejected",
        tone: "success",
      });
      setReason("");
    } catch (err) {
      toast({
        title: "The decision was not recorded",
        description: err instanceof Error ? err.message : undefined,
        tone: "error",
      });
      throw err;
    }
  };

  const riskTone = proposal.risk === "high" ? "critical" : proposal.risk === "medium" ? "warning" : "info";
  return (
    <div className="sticky bottom-0 z-10 -mx-4 mt-4 border-t border-border bg-bg/95 px-4 py-3 shadow-[0_-4px_12px_rgba(0,0,0,0.06)] backdrop-blur md:-mx-6 md:px-6">
      <div className="flex flex-wrap items-center gap-3">
        <div className="min-w-0 flex-1">
          {decision?.summary && <p className="line-clamp-2 text-sm">{decision.summary}</p>}
          <div className="mt-1 flex flex-wrap items-center gap-2 text-xs">
            <code className="rounded bg-surface-2 px-1.5 py-0.5">
              {proposal.action}(
              {Object.entries(proposal.params)
                .map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`)
                .join(", ")}
              )
            </code>
            <Badge tone={riskTone}>risk {proposal.risk}</Badge>
            {proposal.undo != null && (
              <span className="text-text-muted">
                undo: {typeof proposal.undo === "string" ? proposal.undo : JSON.stringify(proposal.undo)}
              </span>
            )}
            <Badge tone={proposal.policy.allowed ? "resolved" : "critical"}>
              {proposal.policy.allowed ? <ShieldCheck className="size-3" /> : <ShieldX className="size-3" />}
              policy {proposal.policy.allowed ? "passed" : proposal.policy.reasons.join(", ") || "blocked"}
            </Badge>
            <StatusBadge status={proposal.status} />
            <span className="font-mono text-text-muted" title={proposal.hash}>
              #{proposal.hash_short}
            </span>
          </div>
          {execution && (
            <p className="mt-1 text-xs text-text-muted">
              Execution {execution.status}
              {execution.dry_run ? " (dry run)" : ""}
              {verification ? ` · verification: ${verification.replace(/_/g, " ")}` : ""}
            </p>
          )}
        </div>
        {waiting && canApprove && (
          <div className="flex gap-2">
            <Button
              variant="outline"
              onClick={() => {
                setRejecting(true);
              }}
            >
              Reject
            </Button>
            <Button
              onClick={() => {
                setApproving(true);
              }}
            >
              Approve
            </Button>
          </div>
        )}
        {waiting && !canApprove && (
          <p className="text-xs text-text-muted">Only approvers can approve or reject actions.</p>
        )}
      </div>
      <ConfirmDialog
        open={approving}
        onOpenChange={setApproving}
        title={`Approve ${proposal.action}?`}
        description="The executor checks the policy again and runs the action; the outcome is verified against telemetry."
        confirmLabel="Approve"
        onConfirm={() => submit("approve")}
      />
      <ConfirmDialog
        open={rejecting}
        onOpenChange={setRejecting}
        title="Reject the proposal"
        danger
        confirmLabel="Reject"
        confirmDisabled={reason.trim().length < MIN_REASON}
        onConfirm={() => submit("reject")}
      >
        <Label htmlFor="reject-reason">Reason (at least {MIN_REASON} characters)</Label>
        <Textarea
          id="reject-reason"
          className="mt-1"
          value={reason}
          maxLength={1000}
          onChange={(e) => {
            setReason(e.target.value);
          }}
        />
      </ConfirmDialog>
    </div>
  );
}
