/** Metric sparkline with the incident window shaded and markers (Recharts; lazy-loaded). */
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceArea,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import type { MetricSeries } from "./evidence";

export interface Marker {
  t: number;
  label: string;
}

const time = (t: number) => new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

export default function MetricChart({
  series,
  shadeFrom,
  markers,
}: {
  series: MetricSeries;
  shadeFrom: number | null;
  markers: Marker[];
}) {
  const first = series.points[0]?.t ?? 0;
  const last = series.points[series.points.length - 1]?.t ?? 0;
  const inRange = (t: number) => t >= first && t <= last;
  return (
    <div className="h-44" role="img" aria-label={`Line chart of ${series.label}`}>
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={series.points} margin={{ top: 6, right: 8, bottom: 0, left: -12 }}>
          <CartesianGrid vertical={false} stroke="var(--border)" />
          <XAxis
            dataKey="t"
            type="number"
            domain={[first, last]}
            tickFormatter={time}
            stroke="var(--text-muted)"
            fontSize={11}
          />
          <YAxis stroke="var(--text-muted)" fontSize={11} width={48} />
          <Tooltip
            labelFormatter={(t) => time(Number(t))}
            contentStyle={{
              background: "var(--bg)",
              border: "1px solid var(--border)",
              borderRadius: 8,
              fontSize: 12,
            }}
          />
          {shadeFrom !== null && inRange(shadeFrom) && (
            <ReferenceArea x1={shadeFrom} x2={last} fill="var(--sev-critical)" fillOpacity={0.08} />
          )}
          {series.baselineMedian !== null && (
            <ReferenceLine
              y={series.baselineMedian}
              stroke="var(--text-muted)"
              strokeDasharray="4 4"
              label={{ value: "baseline", fontSize: 10, fill: "var(--text-muted)" }}
            />
          )}
          {markers
            .filter((m) => inRange(m.t))
            .map((m) => (
              <ReferenceLine
                key={`${m.label}-${String(m.t)}`}
                x={m.t}
                stroke="var(--chart-3)"
                label={{ value: m.label, fontSize: 10, fill: "var(--chart-3)", position: "insideTopLeft" }}
              />
            ))}
          <Line
            type="monotone"
            dataKey="v"
            name={series.label}
            stroke="var(--chart-1)"
            dot={false}
            strokeWidth={2}
            isAnimationActive={false}
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
