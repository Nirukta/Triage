import type { TriageSettings, TriageUser } from "@triage/api-client";
import {
  Badge,
  Button,
  ConfirmDialog,
  EmptyState,
  ErrorState,
  Input,
  Label,
  LoadingRows,
  PageHeader,
  Select,
  Table,
  TD,
  TH,
  THead,
  toast,
  TR,
} from "@triage/ui";
import { useQueryClient } from "@tanstack/react-query";
import { createFileRoute } from "@tanstack/react-router";
import { CheckCircle2, CircleSlash, Lock, Power } from "lucide-react";
import { useState } from "react";

import { API, client, hasRole, keys, useIntegrations, useMe, useSettings, useUsers } from "../api";

export const Route = createFileRoute("/settings")({
  component: SettingsPage,
});

/** Budget keys and defaults (app/triage/agents/budget.py `Budgets`). */
export const BUDGETS: { key: string; label: string; fallback: number; min: number; max: number }[] = [
  { key: "tokens", label: "Tokens per incident", fallback: 150_000, min: 10_000, max: 1_000_000 },
  { key: "rounds", label: "Investigation rounds", fallback: 3, min: 1, max: 6 },
  { key: "telemetry_calls", label: "Telemetry tool calls", fallback: 12, min: 1, max: 50 },
  { key: "changes_calls", label: "Changes tool calls", fallback: 10, min: 1, max: 50 },
  { key: "single_calls", label: "Single-agent tool calls", fallback: 22, min: 1, max: 100 },
  { key: "wall_clock_s", label: "Wall clock (seconds)", fallback: 480, min: 60, max: 3600 },
];

/** Validates the budgets form; returns errors by key (empty when valid). */
export function validateBudgets(values: Record<string, string>): Record<string, string> {
  const errors: Record<string, string> = {};
  for (const b of BUDGETS) {
    const raw = values[b.key] ?? "";
    const n = Number(raw);
    if (raw.trim() === "" || !Number.isInteger(n)) errors[b.key] = "Enter a whole number";
    else if (n < b.min || n > b.max) errors[b.key] = `Between ${String(b.min)} and ${String(b.max)}`;
  }
  return errors;
}

async function putSettings(body: Partial<TriageSettings>) {
  return client.request<TriageSettings>(`${API}/settings`, { method: "PUT", json: body });
}

function SettingsPage() {
  const me = useMe();
  const admin = hasRole(me.data, "admin");
  if (me.isPending) return <LoadingRows rows={4} />;
  if (!admin)
    return (
      <EmptyState
        icon={<Lock className="size-8" />}
        title="Admins only"
        description="Settings change how Triage acts on production."
      />
    );
  return (
    <div className="space-y-8">
      <PageHeader title="Settings" />
      <KillSwitch />
      <Budgets />
      <Integrations />
      <Users />
    </div>
  );
}

function KillSwitch() {
  const qc = useQueryClient();
  const settings = useSettings(true);
  const [open, setOpen] = useState(false);
  if (settings.isPending) return <LoadingRows rows={1} />;
  if (settings.isError) return <ErrorState error={settings.error} onRetry={() => void settings.refetch()} />;
  const on = settings.data.kill_switch;
  return (
    <section aria-labelledby="kill" className="rounded-lg border border-border bg-surface p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 id="kill" className="font-medium">
            Kill switch
          </h2>
          <p className="text-sm text-text-muted">
            When on, the executor refuses every action; investigations still run.
          </p>
        </div>
        <div className="flex items-center gap-3">
          <Badge tone={on ? "critical" : "resolved"}>{on ? "Actions blocked" : "Actions allowed"}</Badge>
          <Button
            variant={on ? "outline" : "danger"}
            onClick={() => {
              setOpen(true);
            }}
          >
            <Power className="size-4" /> {on ? "Turn off" : "Turn on"}
          </Button>
        </div>
      </div>
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        danger={!on}
        title={on ? "Allow actions again?" : "Block all actions?"}
        description={
          on
            ? "Approved proposals will run again."
            : "Approved proposals will be refused until the switch is turned off."
        }
        confirmLabel={on ? "Turn off" : "Turn on"}
        onConfirm={async () => {
          const next = await putSettings({ kill_switch: !on });
          qc.setQueryData(keys.settings, next);
          toast({ title: next.kill_switch ? "Kill switch on" : "Kill switch off", tone: "success" });
        }}
      />
    </section>
  );
}

function Budgets() {
  const qc = useQueryClient();
  const settings = useSettings(true);
  const [values, setValues] = useState<Record<string, string> | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  if (!settings.data) return null;
  const stored = settings.data.budgets;
  const current =
    values ?? Object.fromEntries(BUDGETS.map((b) => [b.key, String(stored[b.key] ?? b.fallback)]));

  const submit = async () => {
    const found = validateBudgets(current);
    setErrors(found);
    if (Object.keys(found).length) return;
    try {
      const next = await putSettings({
        budgets: Object.fromEntries(BUDGETS.map((b) => [b.key, Number(current[b.key])])),
      });
      qc.setQueryData(keys.settings, next);
      setValues(null);
      toast({ title: "Budgets saved", tone: "success" });
    } catch (err) {
      toast({
        title: "Budgets not saved",
        description: err instanceof Error ? err.message : undefined,
        tone: "error",
      });
    }
  };

  return (
    <section aria-labelledby="budgets" className="rounded-lg border border-border bg-surface p-4">
      <h2 id="budgets" className="font-medium">
        Budgets
      </h2>
      <p className="text-sm text-text-muted">
        Hard limits per investigation; the agents stop and report when one runs out.
      </p>
      <form
        className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-3"
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
        noValidate
      >
        {BUDGETS.map((b) => (
          <div key={b.key}>
            <Label htmlFor={`budget-${b.key}`}>{b.label}</Label>
            <Input
              id={`budget-${b.key}`}
              inputMode="numeric"
              className="mt-1"
              aria-invalid={Boolean(errors[b.key])}
              aria-describedby={errors[b.key] ? `budget-${b.key}-error` : undefined}
              value={current[b.key] ?? ""}
              onChange={(e) => {
                setValues({ ...current, [b.key]: e.target.value });
              }}
            />
            {errors[b.key] && (
              <p id={`budget-${b.key}-error`} className="mt-1 text-xs text-sev-critical">
                {errors[b.key]}
              </p>
            )}
          </div>
        ))}
        <div className="sm:col-span-2 lg:col-span-3">
          <Button type="submit" disabled={values === null}>
            Save budgets
          </Button>
        </div>
      </form>
    </section>
  );
}

function Integrations() {
  const integrations = useIntegrations(true);
  return (
    <section aria-labelledby="integrations">
      <h2 id="integrations" className="mb-2 font-medium">
        Integrations
      </h2>
      {integrations.isPending && <LoadingRows rows={2} />}
      {integrations.isError && (
        <ErrorState error={integrations.error} onRetry={() => void integrations.refetch()} />
      )}
      {integrations.data && (
        <Table>
          <tbody>
            {Object.entries(integrations.data).map(([k, v]) => (
              <TR key={k}>
                <TD>{k.replace(/_/g, " ")}</TD>
                <TD>
                  {typeof v === "boolean" ? (
                    <Badge tone={v ? "resolved" : "neutral"}>
                      {v ? <CheckCircle2 className="size-3" /> : <CircleSlash className="size-3" />}
                      {v ? "configured" : "not configured"}
                    </Badge>
                  ) : (
                    <code className="text-xs">{v}</code>
                  )}
                </TD>
              </TR>
            ))}
          </tbody>
        </Table>
      )}
    </section>
  );
}

function Users() {
  const qc = useQueryClient();
  const users = useUsers(true);
  const setRole = async (u: TriageUser, role: string) => {
    try {
      await client.request(`${API}/settings/users/${u.id}`, { method: "PUT", json: { role } });
      await qc.invalidateQueries({ queryKey: keys.users });
      toast({ title: `${u.github_login} is now ${role}`, tone: "success" });
    } catch (err) {
      toast({
        title: "Role not changed",
        description: err instanceof Error ? err.message : undefined,
        tone: "error",
      });
    }
  };
  return (
    <section aria-labelledby="users">
      <h2 id="users" className="mb-2 font-medium">
        Users
      </h2>
      {users.isPending && <LoadingRows rows={3} />}
      {users.isError && <ErrorState error={users.error} onRetry={() => void users.refetch()} />}
      {users.data && (
        <Table>
          <THead>
            <tr>
              <TH>GitHub login</TH>
              <TH>Email</TH>
              <TH>Slack</TH>
              <TH>Role</TH>
            </tr>
          </THead>
          <tbody>
            {users.data.items.map((u) => (
              <TR key={u.id}>
                <TD className="font-medium">{u.github_login}</TD>
                <TD className="text-text-muted">{u.email ?? "-"}</TD>
                <TD className="text-text-muted">{u.slack_user_id ?? "-"}</TD>
                <TD>
                  <Select
                    aria-label={`Role of ${u.github_login}`}
                    className="w-32"
                    value={u.role}
                    options={["viewer", "approver", "admin"].map((r) => ({ value: r, label: r }))}
                    onChange={(e) => void setRole(u, e.target.value)}
                  />
                </TD>
              </TR>
            ))}
          </tbody>
        </Table>
      )}
    </section>
  );
}
