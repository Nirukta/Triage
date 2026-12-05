import type { EvalResult } from "@triage/api-client";
import { cn, formatPercent } from "@triage/ui";

import { heatColor, heatInk, heatmap } from "./runs";

/** Scenario x variant grid; a cell's colour and number are the mean top-1 score. Click to list its results. */
export function Heatmap({
  results,
  selected,
  onSelect,
}: {
  results: EvalResult[];
  selected: string | null;
  onSelect: (cell: string | null) => void;
}) {
  const { rows, cols, cells } = heatmap(results);
  return (
    <div className="overflow-x-auto">
      <table
        className="border-separate border-spacing-0.5 text-xs"
        aria-label="Mean top-1 accuracy by scenario and variant"
      >
        <thead>
          <tr>
            <th scope="col" className="px-2 py-1 text-left font-medium text-text-muted">
              Scenario
            </th>
            {cols.map((c) => (
              <th key={c} scope="col" className="min-w-20 px-2 py-1 font-medium text-text-muted capitalize">
                {c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((s) => (
            <tr key={s}>
              <th scope="row" className="px-2 py-1 text-left font-mono font-medium">
                {s}
              </th>
              {cells(s).map((c) => {
                const key = `${c.scenario}|${c.variant}`;
                const label = `${c.scenario} ${c.variant}: ${c.mean === null ? "no runs" : `top-1 ${formatPercent(c.mean)}`} (${String(c.n)} run${c.n === 1 ? "" : "s"})`;
                return (
                  <td key={key} className="p-0">
                    <button
                      type="button"
                      disabled={c.n === 0}
                      title={label}
                      aria-label={label}
                      aria-pressed={selected === key}
                      onClick={() => {
                        onSelect(selected === key ? null : key);
                      }}
                      style={{ background: heatColor(c.mean), color: heatInk(c.mean) }}
                      className={cn(
                        "h-9 w-full rounded font-medium tabular-nums outline-offset-2 transition-shadow",
                        "hover:ring-2 hover:ring-text-muted disabled:cursor-default disabled:hover:ring-0",
                        selected === key && "ring-2 ring-text",
                      )}
                    >
                      {c.mean === null ? "" : formatPercent(c.mean)}
                    </button>
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
      <div className="mt-2 flex items-center gap-2 text-xs text-text-muted" aria-hidden>
        <span>0%</span>
        <span
          className="h-2 w-32 rounded"
          style={{
            background: `linear-gradient(to right, ${heatColor(0)}, ${heatColor(0.5)}, ${heatColor(1)})`,
          }}
        />
        <span>100% top-1</span>
      </div>
    </div>
  );
}
