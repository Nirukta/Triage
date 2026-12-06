/** Answer text with `[n]` citation chips and hover previews (title, page, snippet). */
import type { Citation } from "@triage/api-client";
import { Popover } from "@triage/ui";
import { Fragment } from "react";

import { splitCitations } from "./segments";

export function CitationChip({
  citation,
  n,
  onOpen,
}: {
  citation: Citation | undefined;
  n: number;
  onOpen?: (c: Citation) => void;
}) {
  const chip = (
    <button
      type="button"
      aria-label={
        citation
          ? `Source ${n}: ${citation.document_title}${citation.page ? `, page ${citation.page}` : ""}`
          : `Source ${n}`
      }
      onClick={() => {
        if (citation) onOpen?.(citation);
      }}
      className="mx-0.5 inline-flex h-5 min-w-5 items-center justify-center rounded border border-accent/50 bg-accent/10 px-1 align-baseline text-xs font-medium text-accent hover:bg-accent/20"
    >
      {n}
    </button>
  );
  if (!citation) return chip;
  return (
    <Popover trigger={chip}>
      <p className="font-medium">{citation.document_title}</p>
      {citation.page ? <p className="text-xs text-text-muted">Page {citation.page}</p> : null}
      <p className="mt-2 line-clamp-6 text-xs text-text-muted">{citation.snippet}</p>
      {onOpen && (
        <button
          type="button"
          className="mt-2 text-xs text-accent underline"
          onClick={() => {
            onOpen(citation);
          }}
        >
          Open source
        </button>
      )}
    </Popover>
  );
}

export function AnswerText({
  text,
  citations,
  onOpen,
}: {
  text: string;
  citations: Citation[];
  onOpen?: (c: Citation) => void;
}) {
  const byN = new Map(citations.map((c) => [c.n, c]));
  return (
    <span className="whitespace-pre-wrap">
      {splitCitations(text).map((s, i) =>
        s.kind === "text" ? (
          <Fragment key={i}>{s.text}</Fragment>
        ) : (
          <CitationChip key={i} n={s.n} citation={byN.get(s.n)} onOpen={onOpen} />
        ),
      )}
    </span>
  );
}
