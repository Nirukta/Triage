import type { Usage } from "@triage/api-client";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

export default function UsageChart({ days }: { days: Usage["by_day"] }) {
  return (
    <div className="h-64" role="img" aria-label="Bar chart of questions per day">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={days} margin={{ top: 4, right: 8, bottom: 0, left: -16 }}>
          <CartesianGrid vertical={false} stroke="var(--border)" />
          <XAxis
            dataKey="day"
            tickFormatter={(d: string) => d.slice(5)}
            stroke="var(--text-muted)"
            fontSize={12}
          />
          <YAxis allowDecimals={false} stroke="var(--text-muted)" fontSize={12} />
          <Tooltip
            contentStyle={{ background: "var(--bg)", border: "1px solid var(--border)", borderRadius: 8 }}
          />
          <Bar dataKey="questions" name="Questions" fill="var(--chart-1)" radius={[4, 4, 0, 0]} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}
