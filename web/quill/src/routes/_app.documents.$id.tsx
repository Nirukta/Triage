import type { Citation } from "@triage/api-client";
import { Button, EmptyState, ErrorState, LoadingRows, PageHeader, StatusBadge } from "@triage/ui";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { ArrowLeft, Hourglass } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { API, useConversations, useCreateConversation, useDocument } from "../api";
import { ChatPanel } from "../features/chat/ChatPanel";
import { PdfViewer, type Target } from "../features/viewer/PdfViewer";
import { TextViewer } from "../features/viewer/TextViewer";

export const Route = createFileRoute("/_app/documents/$id")({
  component: DocumentPage,
});

function DocumentPage() {
  const { id } = Route.useParams();
  const navigate = useNavigate();
  const doc = useDocument(id);
  const [target, setTarget] = useState<Target | null>(null);

  const open = (c: Citation) => {
    if (c.document_id !== id) {
      void navigate({ to: "/documents/$id", params: { id: c.document_id } });
      return;
    }
    setTarget({ page: c.page ?? 1, snippet: c.snippet, nonce: Date.now() });
  };

  if (doc.isPending) return <LoadingRows rows={8} />;
  if (doc.isError) return <ErrorState error={doc.error} onRetry={() => void doc.refetch()} />;
  const d = doc.data;
  const fileUrl = `${API}/documents/${d.id}/file`;
  return (
    <div className="flex h-[calc(100vh-7rem)] flex-col">
      <PageHeader
        title={d.title}
        description={
          <span className="flex items-center gap-2">
            <StatusBadge status={d.status} />
            {d.pages ? `${String(d.pages)} pages` : null}
          </span>
        }
        actions={
          <Button asChild variant="outline" size="sm">
            <Link to="/library">
              <ArrowLeft className="size-4" /> Library
            </Link>
          </Button>
        }
      />
      <div className="grid min-h-0 flex-1 gap-4 lg:grid-cols-[1fr_24rem]">
        <section
          aria-label="Document"
          className="min-h-0 overflow-auto rounded-lg border border-border bg-surface p-4"
        >
          {d.mime.includes("pdf") ? (
            <PdfViewer url={fileUrl} target={target} />
          ) : (
            <TextViewer url={fileUrl} markdown={d.mime.includes("markdown")} target={target} />
          )}
        </section>
        <section
          aria-label="Chat about this document"
          className="flex min-h-[24rem] flex-col rounded-lg border border-border p-3"
        >
          {d.status === "ready" ? (
            <ScopedChat documentId={d.id} onOpen={open} />
          ) : (
            <EmptyState
              icon={<Hourglass className="size-8" />}
              title="Not ready for questions yet"
              description="Questions work once the document is indexed."
            />
          )}
        </section>
      </div>
    </div>
  );
}

/** Reuses this document's conversation, or starts one on first visit. */
function ScopedChat({ documentId, onOpen }: { documentId: string; onOpen: (c: Citation) => void }) {
  const conversations = useConversations();
  const create = useCreateConversation();
  const existing = useMemo(
    () =>
      conversations.data?.find(
        (c) => c.scope_document_ids.length === 1 && c.scope_document_ids[0] === documentId,
      ),
    [conversations.data, documentId],
  );
  const { mutate, isIdle } = create;
  useEffect(() => {
    if (conversations.isSuccess && !existing && isIdle) mutate([documentId]);
  }, [conversations.isSuccess, existing, isIdle, mutate, documentId]);

  const id = existing?.id ?? create.data?.id;
  if (conversations.isError || create.isError)
    return (
      <ErrorState error={conversations.error ?? create.error} onRetry={() => void conversations.refetch()} />
    );
  if (!id) return <LoadingRows rows={3} />;
  return <ChatPanel conversationId={id} onOpenCitation={onOpen} placeholder="Ask about this document..." />;
}
