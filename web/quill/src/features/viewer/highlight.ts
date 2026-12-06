/** Locating a citation snippet in document text (pure, tested). */

export function normalise(text: string): string {
  return text.replace(/\s+/g, " ").trim().toLowerCase();
}

/**
 * Character range of `snippet` in `text`, matching whitespace loosely. Snippets can be cut
 * mid-sentence or end with "…", so the longest prefix (down to 24 characters) that occurs wins.
 */
export function findSnippet(text: string, snippet: string): [number, number] | null {
  const clean = snippet
    .replace(/[…]+$/u, "")
    .replace(/\.\.\.$/, "")
    .trim();
  if (clean.length < 3) return null;
  const words = clean.split(/\s+/).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  for (let n = words.length; n > 0; n--) {
    const candidate = words.slice(0, n);
    if (candidate.join(" ").length < Math.min(24, clean.length)) break;
    const re = new RegExp(candidate.join("\\s+"), "i");
    const m = re.exec(text);
    if (m) return [m.index, m.index + m[0].length];
  }
  return null;
}

/** Indexes of PDF text-layer items that belong to the snippet (items of 3+ characters). */
export function matchingItems(items: string[], snippet: string): number[] {
  const target = normalise(snippet);
  if (!target) return [];
  const out: number[] = [];
  items.forEach((item, i) => {
    const t = normalise(item);
    if (t.length >= 3 && target.includes(t)) out.push(i);
  });
  return out;
}
