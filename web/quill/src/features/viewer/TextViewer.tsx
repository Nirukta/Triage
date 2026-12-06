/** Markdown and plain-text viewer; a citation target highlights and scrolls to its snippet. */
import { ErrorState, LoadingRows, MarkdownView } from "@triage/ui";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import { client } from "../../api";
import { findSnippet } from "./highlight";
import type { Target } from "./PdfViewer";

export function TextViewer({
  url,
  markdown,
  target,
}: {
  url: string;
  markdown: boolean;
  target: Target | null;
}) {
  const file = useQuery({
    queryKey: ["file", url],
    queryFn: () => client.request<string>(url, { headers: { Accept: "text/plain" } }),
    staleTime: Infinity,
  });
  const mark = useRef<HTMLElement>(null);

  useEffect(() => {
    mark.current?.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [target?.nonce]);

  if (file.isPending) return <LoadingRows rows={10} />;
  if (file.isError) return <ErrorState error={file.error} onRetry={() => void file.refetch()} />;
  const text = file.data;
  const range = target ? findSnippet(text, target.snippet) : null;

  // Rendered Markdown reads better; while a citation is highlighted the raw text is shown so the
  // highlight lines up exactly with the cited passage.
  if (!range) {
    return markdown ? (
      <MarkdownView markdown={text} />
    ) : (
      <pre className="font-sans text-sm leading-relaxed whitespace-pre-wrap">{text}</pre>
    );
  }
  return (
    <pre className="font-sans text-sm leading-relaxed whitespace-pre-wrap">
      {text.slice(0, range[0])}
      <mark ref={mark} className="quill-hit">
        {text.slice(range[0], range[1])}
      </mark>
      {text.slice(range[1])}
    </pre>
  );
}
