/** Live status: follows `/documents/{id}/status/stream` until the document settles. */
import { type QuillDocument, useEventStream } from "@triage/api-client";
import { Progress, StatusBadge, toast } from "@triage/ui";
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { API, client, refreshDocuments } from "../../api";
import { isFinal, processingStep } from "./status";

function useLiveStatus(doc: QuillDocument): string {
  const qc = useQueryClient();
  const [status, setStatus] = useState<string>(doc.status);
  const live = !isFinal(doc.status);
  useEventStream(client, live ? `${API}/documents/${doc.id}/status/stream` : null, {
    enabled: live,
    onEvent: (event, data) => {
      if (event !== "status" || typeof data !== "object" || data === null) return;
      const next = String((data as { status: unknown }).status);
      setStatus(next);
      if (next === "ready") toast({ title: `${doc.title} is ready`, tone: "success" });
      if (next === "failed") {
        const error = (data as { error?: unknown }).error;
        toast({
          title: `${doc.title} failed`,
          description: typeof error === "string" ? error : undefined,
          tone: "error",
        });
      }
      if (isFinal(next) || next === "deleted") void refreshDocuments(qc);
    },
  });
  return live ? status : doc.status;
}

export function LiveStatus({ doc }: { doc: QuillDocument }) {
  return <StatusBadge status={useLiveStatus(doc)} />;
}

/** Badge plus, while processing, a progress bar with the current step in plain words. */
export function LiveProgress({ doc }: { doc: QuillDocument }) {
  const status = useLiveStatus(doc);
  const step = isFinal(status) ? null : processingStep(status);
  return (
    <div className="flex flex-col items-end gap-1.5">
      <StatusBadge status={status} />
      {step && (
        <div className="w-28">
          <Progress value={step.pct} label={step.text} className="h-1" />
          <p className="mt-1 text-right text-[11px] text-text-muted">{step.text}</p>
        </div>
      )}
    </div>
  );
}
