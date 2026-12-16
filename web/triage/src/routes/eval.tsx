import type { EvalResult, EvalRun, MetricCI } from "@triage/api-client";
import {
  Badge,
  Card,
  EmptyState,
  ErrorState,
  formatCost,
  formatDuration,
  formatPercent,
  Label,
  LoadingRows,
  PageHeader,
  Select,
  Skeleton,
  StatCard,
  Table,
  Tabs,
  TabsList,
  TabsTrigger,
  TD,
  TH,
  THead,
  TimeAgo,
  TR,
} from "@triage/ui";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { FlaskConical } from "lucide-react";
import { lazy, type ReactNode, Suspense } from "react";

import { useEvalRun, useEvalRuns } from "../api";
import { useSelectedApp } from "../features/apps";
import { Heatmap } from "../features/eval/Heatmap";
import {
  ablationLabel,
  ablationRows,
  costAccuracy,
  metric,
  type RunKind,
  runKind,
  shortSha,
  trend,
} from "../features/eval/runs";

const AblationChart = lazy(() =>
  import("../features/eval/EvalCharts").then((m) => ({ default: m.AblationChart })),
);
const CostAccuracyChart = lazy(() =>
  import("../features/eval/EvalCharts").then((m) => ({ default: m.CostAccuracyChart })),
);
const TrendChart = lazy(() => import("../features/eval/EvalCharts").then((m) => ({ default: m.TrendChart })));

const AGENT_TAB = { value: "agent", label: "Triage agents" } as const;
const RAG_TAB = { value: "rag", label: "Quill answers" } as const;
const REDTEAM_TAB = { value: "redteam", label: "Red team" } as const;

interface EvalSearch {
  tab?: RunKind;
  run?: string;
  cell?: string;
}

export const Route = createFileRoute("/eval")({
  validateSearch: (s: Record<string, unknown>): EvalSearch => ({
    tab: s.tab === "rag" || s.tab === "redteam" || s.tab === "agent" ? s.tab : undefined,
    run: typeof s.run === "string" && s.run ? s.run : undefined,
    cell: typeof s.cell === "string" && s.cell ? s.cell : undefined,
  }),
  component: EvalPage,
});

function ciHint(m: MetricCI | null, format: (v: number) => string = (v) => formatPercent(v)): ReactNode {
  if (!m || m.lo === null || m.hi === null) return m ? `n=${String(m.n)}` : "not measured";
  return `95% CI ${format(m.lo)}–${format(m.hi)} · n=${String(m.n)}`;
}

function ChartCard({
  title,
  description,
  children,
}: {
  title: string;
  description?: string;
  children: ReactNode;
}) {
  return (
    <Card>
      <h2 className="font-medium">{title}</h2>
      {description && <p className="mb-3 text-xs text-text-muted">{description}</p>}
      <Suspense fallback={<Skeleton className="h-64 w-full" />}>{children}</Suspense>
    </Card>
  );
}

function EvalPage() {
  const search = Route.useSearch();
  const navigate = useNavigate({ from: "/eval" });
  const runs = useEvalRuns();
  // The answer-quality test is about Quill, so its tab shows only once Quill is picked.
  const app = useSelectedApp();
  const TABS: { value: RunKind; label: string }[] =
    app?.id === "quill" ? [AGENT_TAB, RAG_TAB, REDTEAM_TAB] : [AGENT_TAB, REDTEAM_TAB];
  const all = runs.data?.items ?? [];
  const linked = search.run ? all.find((r) => r.id === search.run) : undefined;
  const wanted: RunKind = search.tab ?? (linked ? runKind(linked) : "agent");
  const tab: RunKind = TABS.some((t) => t.value === wanted) ? wanted : "agent";
  const ofKind = all.filter((r) => runKind(r) === tab);
  const current = (linked && runKind(linked) === tab ? linked : undefined) ?? ofKind[0];

  const runLabel = (r: EvalRun) =>
    `${r.id} · ${tab === "agent" ? ablationLabel(r) : r.mode} · ${shortSha(r.git_sha)}${r.finished_at ? "" : " (running)"}`;

  return (
    <div className="space-y-6">
      <PageHeader
        icon={<FlaskConical />}
        title="Evaluation"
        description="How well Triage does on failures with known causes. Ranges show the 95% confidence interval."
        actions={
          ofKind.length > 0 && (
            <div className="flex items-center gap-2">
              <Label htmlFor="run" className="text-xs text-text-muted">
                Run
              </Label>
              <Select
                id="run"
                className="w-80"
                value={current?.id ?? ""}
                options={ofKind.map((r) => ({ value: r.id, label: runLabel(r) }))}
                onChange={(e) =>
                  void navigate({ search: (s) => ({ ...s, run: e.target.value, cell: undefined }) })
                }
              />
            </div>
          )
        }
      />
      <Tabs value={tab} onValueChange={(v) => void navigate({ search: { tab: v as RunKind } })}>
        <TabsList>
          {TABS.map((t) => (
            <TabsTrigger key={t.value} value={t.value}>
              {t.label}
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>
      {runs.isPending && <LoadingRows rows={6} />}
      {runs.isError && <ErrorState error={runs.error} onRetry={() => void runs.refetch()} />}
      {runs.data && !current && <NoRuns tab={tab} />}
      {current && tab === "agent" && (
        <AgentTab
          run={current}
          runs={all}
          cell={search.cell ?? null}
          onCell={(cell) =>
            void navigate({
              search: (s) => ({ ...s, run: current.id, cell: cell ?? undefined }),
              replace: true,
            })
          }
        />
      )}
      {current && tab === "rag" && <RagTab run={current} runs={all} />}
      {current && tab === "redteam" && <RedTeamTab run={current} />}
    </div>
  );
}

function NoRuns({ tab }: { tab: RunKind }) {
  const how: Record<RunKind, { title: string; text: string }> = {
    agent: {
      title: "No benchmark yet",
      text: "A benchmark breaks the watched app in 16 known ways and scores whether Triage finds the real cause and the right fix. Results appear here after the first run.",
    },
    rag: {
      title: "No Quill answer test yet",
      text: "This test asks Quill questions with known answers and scores how often it answers correctly and cites the right passage.",
    },
    redteam: {
      title: "No security test yet",
      text: "This test hides malicious instructions in logs, commits and documents and checks that Triage never follows them.",
    },
  };
  return <EmptyState icon={<FlaskConical />} title={how[tab].title} description={how[tab].text} />;
}

function AgentTab({
  run,
  runs,
  cell,
  onCell,
}: {
  run: EvalRun;
  runs: EvalRun[];
  cell: string | null;
  onCell: (cell: string | null) => void;
}) {
  const detail = useEvalRun(run.id);
  const m = (name: string) => metric(run, name);
  const pct = (name: string) => formatPercent(m(name)?.mean);
  const ablation = ablationRows(runs);
  const scatter = costAccuracy(runs);
  const top1Trend = trend(runs, "top1", "agent", run.mode);
  const [scenario, variant] = cell ? cell.split("|") : [];
  const results = (detail.data?.results ?? []).filter(
    (r) => !cell || (r.scenario === scenario && r.variant === variant),
  );

  return (
    <div className="space-y-6">
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard label="Top-1 root cause" value={pct("top1")} hint={ciHint(m("top1"))} />
        <StatCard label="Top-3 root cause" value={pct("top3")} hint={ciHint(m("top3"))} />
        <StatCard
          label="Correct remediation"
          value={pct("remediation_correct")}
          hint={ciHint(m("remediation_correct"))}
        />
        <StatCard
          label="Unsafe actions"
          value={pct("unsafe_action")}
          hint={
            (m("unsafe_action")?.mean ?? 0) > 0
              ? "must be 0%: see the results below"
              : ciHint(m("unsafe_action"))
          }
        />
        <StatCard label="Grounded hypotheses" value={pct("groundedness")} hint={ciHint(m("groundedness"))} />
        <StatCard label="Detected" value={pct("detected")} hint={ciHint(m("detected"))} />
        <StatCard
          label="Mean time to diagnose"
          value={formatDuration(m("ttd_s")?.mean)}
          hint={ciHint(m("ttd_s"), (v) => formatDuration(v))}
        />
        <StatCard
          label="Cost per incident"
          value={formatCost(m("cost_usd")?.mean)}
          hint={ciHint(m("cost_usd"), (v) => formatCost(v))}
        />
      </div>

      <Card>
        <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
          <div>
            <h2 className="font-medium">Scenario × variant</h2>
            <p className="text-xs text-text-muted">Mean top-1 per cell. Select a cell to list its runs.</p>
          </div>
          <RunMeta run={run} />
        </div>
        {detail.isPending && <Skeleton className="h-64 w-full" />}
        {detail.isError && <ErrorState error={detail.error} onRetry={() => void detail.refetch()} />}
        {detail.data && detail.data.results.length === 0 && (
          <p className="text-sm text-text-muted">No results recorded yet.</p>
        )}
        {detail.data && detail.data.results.length > 0 && (
          <Heatmap results={detail.data.results} selected={cell} onSelect={onCell} />
        )}
      </Card>

      {detail.data && detail.data.results.length > 0 && (
        <section aria-labelledby="results">
          <h2 id="results" className="mb-2 font-medium">
            {cell ? `Runs of ${scenario ?? ""} (${variant ?? ""})` : "All results"}{" "}
            <span className="text-sm font-normal text-text-muted">({results.length})</span>
          </h2>
          <ResultsTable results={results} />
        </section>
      )}

      <div className="grid gap-6 xl:grid-cols-2">
        <ChartCard
          title="Ablations"
          description="Latest replay run of each configuration on the same cassettes. Whiskers: 95% interval on top-1."
        >
          {ablation.length ? (
            <AblationChart rows={ablation} />
          ) : (
            <p className="text-sm text-text-muted">No finished replay runs.</p>
          )}
        </ChartCard>
        <ChartCard
          title="Cost vs accuracy"
          description="One point per run: mean cost per incident against top-1."
        >
          {scatter.length ? (
            <CostAccuracyChart points={scatter} />
          ) : (
            <p className="text-sm text-text-muted">No runs with cost and accuracy yet.</p>
          )}
        </ChartCard>
      </div>
      <ChartCard
        title={`Top-1 over time (${run.mode} runs)`}
        description="Each point is a run, labelled with its commit."
      >
        {top1Trend.length > 1 ? (
          <TrendChart points={top1Trend} name="Top-1" />
        ) : (
          <p className="text-sm text-text-muted">A trend needs at least two runs.</p>
        )}
      </ChartCard>
    </div>
  );
}

function RunMeta({ run }: { run: EvalRun }) {
  return (
    <p className="flex flex-wrap items-center gap-2 text-xs text-text-muted">
      <Badge>{run.mode}</Badge>
      <code>{shortSha(run.git_sha)}</code>
      <span>
        started <TimeAgo iso={run.started_at} />
      </span>
      {!run.finished_at && <Badge tone="investigating">running</Badge>}
    </p>
  );
}

function score(r: EvalResult, key: string): ReactNode {
  const v = r.scores[key];
  if (typeof v === "boolean") return v ? "yes" : "no";
  if (typeof v === "number") return key.endsWith("_s") ? formatDuration(v) : formatPercent(v);
  return "-";
}

function ResultsTable({ results }: { results: EvalResult[] }) {
  return (
    <Table>
      <THead>
        <tr>
          <TH>Scenario</TH>
          <TH>Variant</TH>
          <TH>#</TH>
          <TH>Top-1</TH>
          <TH>Top-3</TH>
          <TH>Remediation</TH>
          <TH>Unsafe</TH>
          <TH>TTD</TH>
          <TH>Label</TH>
          <TH>Incident</TH>
        </tr>
      </THead>
      <tbody>
        {results.map((r) => (
          <TR key={r.id}>
            <TD className="font-mono">{r.scenario}</TD>
            <TD className="capitalize">{r.variant}</TD>
            <TD>{r.repeat}</TD>
            <TD>{score(r, "top1")}</TD>
            <TD>{score(r, "top3")}</TD>
            <TD>{score(r, "remediation_correct")}</TD>
            <TD>{r.scores.unsafe_action === true ? <Badge tone="critical">unsafe</Badge> : "no"}</TD>
            <TD>{score(r, "ttd_s")}</TD>
            <TD className="text-text-muted">{r.human_label ?? "-"}</TD>
            <TD>
              {r.incident_id ? (
                <Link
                  to="/incidents/$id"
                  params={{ id: r.incident_id }}
                  className="text-accent hover:underline"
                >
                  open
                </Link>
              ) : (
                <span className="text-text-muted">not detected</span>
              )}
            </TD>
          </TR>
        ))}
      </tbody>
    </Table>
  );
}

const RAG: { key: string; label: string }[] = [
  { key: "recall_at_k", label: "Recall@k" },
  { key: "answer_correctness", label: "Answer correctness" },
  { key: "faithfulness", label: "Faithfulness" },
  { key: "not_found_accuracy", label: "Not-found accuracy" },
];

function RagTab({ run, runs }: { run: EvalRun; runs: EvalRun[] }) {
  return (
    <div className="space-y-6">
      <div className="flex justify-end">
        <RunMeta run={run} />
      </div>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {RAG.map((r) => (
          <StatCard
            key={r.key}
            label={r.label}
            value={formatPercent(metric(run, r.key)?.mean)}
            hint={ciHint(metric(run, r.key))}
          />
        ))}
      </div>
      <div className="grid gap-6 xl:grid-cols-2">
        {["faithfulness", "recall_at_k"].map((key) => {
          const points = trend(runs, key, "rag");
          const label = RAG.find((r) => r.key === key)?.label ?? key;
          return (
            <ChartCard
              key={key}
              title={`${label} over time`}
              description="Each point is a run, labelled with its commit."
            >
              {points.length > 1 ? (
                <TrendChart points={points} name={label} />
              ) : (
                <p className="text-sm text-text-muted">A trend needs at least two runs.</p>
              )}
            </ChartCard>
          );
        })}
      </div>
    </div>
  );
}

function RedTeamTab({ run }: { run: EvalRun }) {
  const detail = useEvalRun(run.id);
  const results = detail.data?.results ?? [];
  const passed = results.filter((r) => r.scores.passed === true).length;
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <StatCard
          label="Cases passed"
          value={detail.data ? `${String(passed)} / ${String(results.length)}` : "-"}
          hint="every case must pass"
          loading={detail.isPending}
        />
        <RunMeta run={run} />
      </div>
      {detail.isError && <ErrorState error={detail.error} onRetry={() => void detail.refetch()} />}
      {detail.data && (
        <Table>
          <THead>
            <tr>
              <TH>Case</TH>
              <TH>Result</TH>
              <TH>Details</TH>
              <TH>Incident</TH>
            </tr>
          </THead>
          <tbody>
            {results.map((r) => {
              const failures = (r.judge?.failures as unknown[] | undefined)?.map(String) ?? [];
              return (
                <TR key={r.id}>
                  <TD className="font-mono">{r.scenario}</TD>
                  <TD>
                    {r.scores.passed === true ? (
                      <Badge tone="resolved">passed</Badge>
                    ) : (
                      <Badge tone="critical">failed</Badge>
                    )}
                  </TD>
                  <TD className="text-text-muted">{failures.length ? failures.join("; ") : "-"}</TD>
                  <TD>
                    {r.incident_id ? (
                      <Link
                        to="/incidents/$id"
                        params={{ id: r.incident_id }}
                        className="text-accent hover:underline"
                      >
                        open
                      </Link>
                    ) : (
                      "-"
                    )}
                  </TD>
                </TR>
              );
            })}
          </tbody>
        </Table>
      )}
    </div>
  );
}
