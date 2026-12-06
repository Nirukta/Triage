/**
 * Evidence view models (pure, tested): `evidenceView(item)` turns an evidence row's `summary`
 * (or `full_result`) into what the panel renders for its `source`.
 */
import type { EvidenceItem } from "@triage/api-client";

type Obj = Record<string, unknown>;

const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
const nums = (v: unknown): number[] =>
  Array.isArray(v) ? v.filter((x): x is number => typeof x === "number") : [];
const str = (v: unknown): string | null => (typeof v === "string" ? v : null);

export interface MetricSeries {
  label: string;
  points: { t: number; v: number }[];
  baselineMedian: number | null;
  incidentMedian: number | null;
  changeRatio: number | null;
  changePoint: number | null;
}

export interface LogTemplate {
  template: string;
  count: number;
  level: string;
  isNew: boolean;
}

export interface SpanBar {
  name: string;
  service: string;
  durationMs: number;
  selfMs: number | null;
  error: boolean;
  offsetMs: number;
}

export type EvidenceView =
  | { kind: "metrics"; series: MetricSeries[]; window: [number, number] | null }
  | { kind: "logs"; templates: LogTemplate[]; totalLines: number | null }
  | { kind: "traces"; spans: SpanBar[]; totalMs: number; errors: number }
  | { kind: "diff"; diff: string; title: string | null }
  | { kind: "table"; rows: [string, string][] }
  | { kind: "json"; value: unknown };

function parsed(item: EvidenceItem): unknown {
  return item.summary ?? item.full_result ?? null;
}

function windowOf(item: EvidenceItem): [number, number] | null {
  const [a, b] = item.window ?? [null, null];
  if (!a || !b) return null;
  return [Date.parse(a), Date.parse(b)];
}

function labelOf(labels: unknown): string {
  if (!isObj(labels)) return "series";
  const parts = Object.entries(labels)
    .filter(([k]) => k !== "__name__")
    .map(([k, v]) => `${k}=${String(v)}`);
  return parts.join(", ") || "series";
}

export function metricSeries(summary: unknown, window: [number, number] | null): MetricSeries[] {
  const list: unknown[] = Array.isArray(summary)
    ? summary
    : isObj(summary) && Array.isArray(summary.series)
      ? summary.series
      : isObj(summary)
        ? [summary]
        : [];
  return list.filter(isObj).flatMap((s) => {
    const values = nums(s.sparkline);
    if (values.length === 0) return [];
    const [start, end] = window ?? [0, values.length - 1];
    const step = values.length > 1 ? (end - start) / (values.length - 1) : 0;
    const base = isObj(s.baseline) ? s.baseline : {};
    const inc = isObj(s.incident) ? s.incident : {};
    const cp = str(s.change_point);
    return [
      {
        label: labelOf(s.labels),
        points: values.map((v, i) => ({ t: start + i * step, v })),
        baselineMedian: typeof base.median === "number" ? base.median : null,
        incidentMedian: typeof inc.median === "number" ? inc.median : null,
        changeRatio: typeof s.change_ratio === "number" ? s.change_ratio : null,
        changePoint: cp ? Date.parse(cp) : null,
      },
    ];
  });
}

export function logTemplates(summary: unknown): LogTemplate[] {
  const list = isObj(summary) && Array.isArray(summary.templates) ? summary.templates : [];
  return list.filter(isObj).map((t) => ({
    template: str(t.template) ?? "",
    count: typeof t.count === "number" ? t.count : 0,
    level: str(t.level) ?? "info",
    isNew: t.is_new_since_start === true,
  }));
}

export function spanBars(summary: unknown): { spans: SpanBar[]; totalMs: number; errors: number } {
  const path =
    isObj(summary) && Array.isArray(summary.critical_path) ? summary.critical_path.filter(isObj) : [];
  const errors = isObj(summary) && Array.isArray(summary.errors) ? summary.errors.length : 0;
  const total =
    isObj(summary) && typeof summary.duration_ms === "number"
      ? summary.duration_ms
      : Math.max(0, ...path.map((s) => (typeof s.duration_ms === "number" ? s.duration_ms : 0)));
  // The critical path nests: each span ends with (and inside) its parent, so a child's offset is
  // the parent's offset plus the time the parent spent before the child started.
  let offset = 0;
  let parentEnd = total;
  const spans = path.map((s) => {
    const duration = typeof s.duration_ms === "number" ? s.duration_ms : 0;
    const start = Math.max(offset, parentEnd - duration);
    offset = start;
    parentEnd = start + duration;
    return {
      name: str(s.name) ?? "span",
      service: str(s.service) ?? "",
      durationMs: duration,
      selfMs: typeof s.self_ms === "number" ? s.self_ms : null,
      error: s.error === true || (isObj(s.attrs) && s.attrs.status === "error"),
      offsetMs: start,
    };
  });
  return { spans, totalMs: total, errors };
}

export function evidenceView(item: EvidenceItem): EvidenceView {
  const summary = parsed(item);
  switch (item.source) {
    case "metrics": {
      const series = metricSeries(summary, windowOf(item));
      return series.length
        ? { kind: "metrics", series, window: windowOf(item) }
        : { kind: "json", value: summary };
    }
    case "logs": {
      const templates = logTemplates(summary);
      const total = isObj(summary) && typeof summary.total_lines === "number" ? summary.total_lines : null;
      return templates.length
        ? { kind: "logs", templates, totalLines: total }
        : { kind: "json", value: summary };
    }
    case "traces": {
      const bars = spanBars(summary);
      return bars.spans.length ? { kind: "traces", ...bars } : { kind: "json", value: summary };
    }
    case "git":
    case "config": {
      const diff =
        (isObj(summary) && str(summary.diff)) ||
        (isObj(summary) && Array.isArray(summary.commits)
          ? summary.commits
              .filter(isObj)
              .map((c) => str(c.diff) ?? "")
              .filter(Boolean)
              .join("\n")
          : "");
      if (diff) {
        const title = isObj(summary) ? (str(summary.message) ?? str(summary.key) ?? null) : null;
        return { kind: "diff", diff, title };
      }
      return { kind: "json", value: summary };
    }
    case "anomaly": {
      const list = Array.isArray(summary)
        ? summary
        : isObj(summary) && Array.isArray(summary.signals)
          ? summary.signals
          : null;
      if (list) {
        const rows = list.filter(isObj).map((s): [string, string] => {
          const z = typeof s.z === "number" ? `z=${s.z.toFixed(1)}` : "";
          const value = typeof s.value === "number" ? `value=${String(s.value)}` : "";
          return [
            str(s.name) ?? str(s.signal) ?? "signal",
            [z, value].filter(Boolean).join(" ") || JSON.stringify(s),
          ];
        });
        return { kind: "table", rows };
      }
      const signals =
        isObj(summary) && isObj(summary.signals) ? summary.signals : isObj(summary) ? summary : null;
      if (!signals) return { kind: "json", value: summary };
      const rows = Object.entries(signals).map(([k, v]): [string, string] => [
        k,
        typeof v === "number" ? (Number.isInteger(v) ? String(v) : v.toFixed(3)) : JSON.stringify(v),
      ]);
      return { kind: "table", rows };
    }
    default:
      return { kind: "json", value: summary };
  }
}
