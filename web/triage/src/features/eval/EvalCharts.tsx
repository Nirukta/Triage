import { formatCost, formatPercent } from "@triage/ui";
import {
  Bar,
  BarChart,
  CartesianGrid,
  ErrorBar,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Scatter,
  ScatterChart,
  Tooltip,
  XAxis,
  YAxis,
  ZAxis,
} from "recharts";

import type { AblationRow, ScatterPoint, TrendPoint } from "./runs";

const axis = { stroke: "var(--text-muted)", fontSize: 12, tickLine: false } as const;
const grid = <CartesianGrid vertical={false} stroke="var(--border)" strokeDasharray="0" />;
const tooltipStyle = {
  contentStyle: { background: "var(--bg)", border: "1px solid var(--border)", borderRadius: 8, fontSize: 12 },
  labelStyle: { color: "var(--text)" },
  itemStyle: { color: "var(--text)" },
};
const pct = (v: unknown) => (typeof v === "number" ? formatPercent(v) : "-");

/** Ablation: top-1, top-3 and remediation per configuration; top-1 carries its 95% interval. */
export function AblationChart({ rows }: { rows: AblationRow[] }) {
  return (
    <div className="h-72" role="img" aria-label="Grouped bar chart of accuracy by ablation configuration">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart
          data={rows}
          margin={{ top: 8, right: 8, bottom: 0, left: -12 }}
          barGap={2}
          barCategoryGap="24%"
        >
          {grid}
          <XAxis dataKey="label" {...axis} interval={0} />
          <YAxis domain={[0, 1]} tickFormatter={pct} {...axis} />
          <Tooltip {...tooltipStyle} cursor={{ fill: "var(--surface-2)" }} formatter={(v) => pct(v)} />
          <Legend wrapperStyle={{ fontSize: 12, color: "var(--text)" }} />
          <Bar dataKey="top1" name="Top-1" fill="var(--chart-1)" radius={[4, 4, 0, 0]}>
            <ErrorBar dataKey="top1_err" width={6} stroke="var(--text-muted)" strokeWidth={1.5} />
          </Bar>
          <Bar dataKey="top3" name="Top-3" fill="var(--chart-2)" radius={[4, 4, 0, 0]} />
          <Bar dataKey="remediation" name="Remediation" fill="var(--chart-3)" radius={[4, 4, 0, 0]} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

/** Cost per incident against top-1 accuracy, one point per run. */
export function CostAccuracyChart({ points }: { points: ScatterPoint[] }) {
  return (
    <div className="h-72" role="img" aria-label="Scatter chart of cost per incident against top-1 accuracy">
      <ResponsiveContainer width="100%" height="100%">
        <ScatterChart margin={{ top: 8, right: 16, bottom: 8, left: -12 }}>
          <CartesianGrid stroke="var(--border)" />
          <XAxis
            type="number"
            dataKey="cost"
            name="Cost per incident"
            tickFormatter={(v: number) => formatCost(v)}
            {...axis}
          />
          <YAxis type="number" dataKey="top1" name="Top-1" domain={[0, 1]} tickFormatter={pct} {...axis} />
          <ZAxis range={[90, 90]} />
          <Tooltip
            {...tooltipStyle}
            cursor={{ stroke: "var(--border)" }}
            content={({ active, payload }) => {
              const p = active ? (payload[0]?.payload as ScatterPoint | undefined) : undefined;
              if (!p) return null;
              return (
                <div className="rounded-lg border border-border bg-bg px-3 py-2 text-xs shadow">
                  <p className="font-medium">{p.label}</p>
                  <p className="text-text-muted">{p.run}</p>
                  <p>
                    Top-1 {formatPercent(p.top1)} · {formatCost(p.cost)} per incident
                  </p>
                </div>
              );
            }}
          />
          <Scatter data={points} fill="var(--chart-1)" stroke="var(--surface)" strokeWidth={2} />
        </ScatterChart>
      </ResponsiveContainer>
    </div>
  );
}

/** A metric over time, labelled with the commit it ran on. */
export function TrendChart({
  points,
  name,
  format = pct,
  domain = [0, 1],
}: {
  points: TrendPoint[];
  name: string;
  format?: (v: unknown) => string;
  domain?: [number, number] | ["auto", "auto"];
}) {
  return (
    <div className="h-64" role="img" aria-label={`Line chart of ${name} by commit`}>
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={points} margin={{ top: 8, right: 16, bottom: 0, left: -12 }}>
          {grid}
          <XAxis dataKey="sha" {...axis} fontFamily="ui-monospace, monospace" />
          <YAxis domain={domain} tickFormatter={format} {...axis} />
          <Tooltip
            {...tooltipStyle}
            cursor={{ stroke: "var(--text-muted)", strokeDasharray: "3 3" }}
            formatter={(v) => format(v)}
            labelFormatter={(_, payload) => {
              const p = payload[0]?.payload as TrendPoint | undefined;
              return p ? `${p.sha} · ${p.run}` : "";
            }}
          />
          <Line
            type="monotone"
            dataKey="value"
            name={name}
            stroke="var(--chart-1)"
            strokeWidth={2}
            dot={{ r: 4, fill: "var(--chart-1)", stroke: "var(--surface)", strokeWidth: 2 }}
            activeDot={{ r: 6 }}
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
