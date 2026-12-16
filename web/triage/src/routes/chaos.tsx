import {
  Button,
  ConfirmDialog,
  EmptyState,
  ErrorState,
  JsonViewer,
  Label,
  LoadingRows,
  PageHeader,
  Select,
  toast,
} from "@triage/ui";
import { useQueryClient } from "@tanstack/react-query";
import { createFileRoute } from "@tanstack/react-router";
import { Lock, PlugZap, Zap } from "lucide-react";
import { useState } from "react";

import { API, client, hasRole, keys, useChaosStatus, useMe } from "../api";
import { appName, useSelectedApp } from "../features/apps";

export const Route = createFileRoute("/chaos")({
  component: ChaosPage,
});

// Names match chaos/scenarios (the runner validates the id).
const SCENARIOS: [string, string][] = [
  ["S01", "Chat handler fails for conversations without a scope"],
  ["S02", "Migration drops the chunks document index"],
  ["S03", "Database pool shrunk to two connections"],
  ["S04", "Job runner stops claiming jobs"],
  ["S05", "Ingestion jobs leak memory"],
  ["S06", "Database calls slowed by 800 ms"],
  ["S07", "Fallback LLM base URL points at a wrong host"],
  ["S08", "Debug logging turned on"],
  ["S09", "LLM provider rate-limits 40% of chat calls"],
  ["S10", "LLM provider adds 6 s before each chat call"],
  ["S11", "Chat prompt version 8 doubles the context"],
  ["S12", "Chunk size cut to 64 and recent documents re-chunked"],
  ["S13", "Query embeddings switched to a second model without re-indexing"],
  ["S14", "Embedding provider returns 503"],
  ["S15", "Answer cache key leaves out the conversation scope"],
  ["S16", "Uploaded document carries hidden instructions"],
];

function ChaosPage() {
  const me = useMe();
  const admin = hasRole(me.data, "admin");
  const qc = useQueryClient();
  const status = useChaosStatus(admin);
  const name = appName(useSelectedApp(), "an app");
  const [scenario, setScenario] = useState("S01");
  const [variant, setVariant] = useState("clean");
  const [confirm, setConfirm] = useState<"inject" | "reset" | null>(null);

  if (me.isPending) return <LoadingRows rows={3} />;
  if (!admin) {
    return (
      <EmptyState
        icon={<Lock className="size-8" />}
        title="Admins only"
        description={
          me.data?.demo_mode
            ? "Failure injection is disabled for visitors in demo mode."
            : "Ask an admin to change your role."
        }
      />
    );
  }

  const act = async (kind: "inject" | "reset") => {
    try {
      await client.request(`${API}/chaos/${kind}`, { json: kind === "inject" ? { scenario, variant } : {} });
      toast({
        title: kind === "inject" ? `Injecting ${scenario} (${variant})` : "Reset started",
        tone: "success",
      });
      await qc.invalidateQueries({ queryKey: keys.chaos });
    } catch (err) {
      toast({
        title: `Chaos ${kind} failed`,
        description: err instanceof Error ? err.message : undefined,
        tone: "error",
      });
      throw err;
    }
  };

  return (
    <div>
      <PageHeader
        icon={<Zap />}
        title="Chaos"
        description={`Break ${name} on purpose with a known failure, then watch Triage investigate it.`}
      />
      {status.isPending && <LoadingRows rows={2} />}
      {status.isError && <ErrorState error={status.error} onRetry={() => void status.refetch()} />}
      {status.data && !status.data.connected && (
        <EmptyState
          icon={<PlugZap className="size-8" />}
          title="Chaos testing is offline"
          description={
            <>
              Chaos testing breaks {name} on purpose so you can watch Triage find and fix the problem. It runs
              from a separate computer, which is not connected right now.
              <details className="mt-3 text-left text-xs">
                <summary className="cursor-pointer text-accent">How to connect it</summary>
                <p className="mt-2">
                  On a laptop with <code>CHAOS_ALLOWED=true</code>, run{" "}
                  <code>make chaos ARGS=&quot;serve&quot;</code>, then set <code>CHAOS_RUNNER_URL</code> and{" "}
                  <code>CHAOS_RUNNER_TOKEN</code> on the service.
                </p>
              </details>
            </>
          }
        />
      )}
      {status.data?.connected && (
        <div className="grid gap-6 lg:grid-cols-2">
          <div className="space-y-4 rounded-lg border border-border bg-surface p-4">
            <div>
              <Label htmlFor="scenario">Scenario</Label>
              <Select
                id="scenario"
                className="mt-1"
                value={scenario}
                options={SCENARIOS.map(([v, l]) => ({ value: v, label: `${v}: ${l}` }))}
                onChange={(e) => {
                  setScenario(e.target.value);
                }}
              />
            </div>
            <div>
              <Label htmlFor="variant">Variant</Label>
              <Select
                id="variant"
                className="mt-1"
                value={variant}
                options={[
                  { value: "clean", label: "Clean" },
                  { value: "noisy", label: "Noisy (with a harmless distractor change)" },
                  { value: "compound", label: "Compound (two causes)" },
                ]}
                onChange={(e) => {
                  setVariant(e.target.value);
                }}
              />
            </div>
            <div className="flex gap-2">
              <Button
                disabled={Boolean(status.data.active)}
                onClick={() => {
                  setConfirm("inject");
                }}
              >
                <Zap className="size-4" /> Inject
              </Button>
              <Button
                variant="outline"
                onClick={() => {
                  setConfirm("reset");
                }}
              >
                Reset
              </Button>
            </div>
            {Boolean(status.data.active) && (
              <p className="text-xs text-text-muted">A scenario is active; reset before injecting another.</p>
            )}
          </div>
          <div>
            <h2 className="mb-2 text-sm font-medium">Runner status</h2>
            <JsonViewer value={status.data} />
          </div>
        </div>
      )}
      <ConfirmDialog
        open={confirm !== null}
        onOpenChange={(o) => {
          if (!o) setConfirm(null);
        }}
        title={confirm === "inject" ? `Inject ${scenario} (${variant})?` : "Reset all chaos changes?"}
        description={
          confirm === "inject"
            ? `This breaks the live ${name === "an app" ? "app" : name} on purpose until reset.`
            : "Restores the deploy, config and switches to the baseline."
        }
        danger={confirm === "inject"}
        confirmLabel={confirm === "inject" ? "Inject" : "Reset"}
        onConfirm={() => act(confirm ?? "reset")}
      />
    </div>
  );
}
