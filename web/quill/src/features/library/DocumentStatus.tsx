/** Live status badge: follows `/documents/{id}/status/stream` until the document settles. */
import { type QuillDocument, useEventStream } from "@triage/api-client";
import { StatusBadge, toast } from "@triage/ui";
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { API, client } from "../../api";
import { isFinal } from "./status";

export function LiveStatus({ doc }: { doc: QuillDocument }) {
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
      if (isFinal(next) || next === "deleted") void qc.invalidateQueries({ queryKey: ["documents"] });
    },
  });
  return <StatusBadge status={live ? status : doc.status} />;
}
