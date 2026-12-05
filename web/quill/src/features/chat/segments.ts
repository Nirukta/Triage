/** Splitting answer text into text runs and `[n]` citation markers (pure, tested). */

export type Segment = { kind: "text"; text: string } | { kind: "cite"; n: number };

const CITE = /\[(\d{1,3})\]/g;

/** Splits answer text into text runs and citation markers (`[2][3]` gives two markers). */
export function splitCitations(text: string): Segment[] {
  const out: Segment[] = [];
  let last = 0;
  for (const m of text.matchAll(CITE)) {
    if (m.index > last) out.push({ kind: "text", text: text.slice(last, m.index) });
    out.push({ kind: "cite", n: Number(m[1]) });
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push({ kind: "text", text: text.slice(last) });
  return out;
}
