import type { Citation, Conversation } from "@triage/api-client";
import {
  Badge,
  Button,
  cn,
  Dialog,
  EmptyState,
  ErrorState,
  Input,
  LoadingRows,
  TimeAgo,
  toast,
} from "@triage/ui";
import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { MessagesSquare, Plus } from "lucide-react";
import { useMemo, useState } from "react";

import { useConversations, useCreateConversation, useDocuments } from "../api";
import { ChatPanel } from "../features/chat/ChatPanel";

export const Route = createFileRoute("/_app/chat")({
  validateSearch: (s: Record<string, unknown>): { c?: string } => ({
    c: typeof s.c === "string" && s.c ? s.c : undefined,
  }),
  component: ChatPage,
});

function ChatPage() {
  const { c } = Route.useSearch();
  const navigate = useNavigate();
  const conversations = useConversations();
  const [picking, setPicking] = useState(false);
  const docs = useDocuments();
  const titles = useMemo(() => new Map((docs.data ?? []).map((d) => [d.id, d.title])), [docs.data]);
  const selected = conversations.data?.find((x) => x.id === c) ?? (c ? undefined : conversations.data?.[0]);

  const openCitation = (cite: Citation) =>
    void navigate({ to: "/documents/$id", params: { id: cite.document_id } });

  return (
    <div className="grid h-[calc(100vh-7rem)] gap-4 md:grid-cols-[16rem_1fr]">
      <aside aria-label="Conversations" className="flex min-h-0 flex-col gap-2">
        <Button
          onClick={() => {
            setPicking(true);
          }}
        >
          <Plus className="size-4" /> New chat
        </Button>
        <div className="min-h-0 flex-1 overflow-auto">
          {conversations.isPending && <LoadingRows rows={5} />}
          {conversations.isError && (
            <ErrorState error={conversations.error} onRetry={() => void conversations.refetch()} />
          )}
          <ul className="flex flex-col gap-1">
            {conversations.data?.map((conv) => (
              <li key={conv.id}>
                <button
                  type="button"
                  onClick={() => void navigate({ to: "/chat", search: { c: conv.id } })}
                  aria-current={selected?.id === conv.id ? "page" : undefined}
                  className={cn(
                    "w-full rounded-md px-3 py-2 text-left text-sm hover:bg-surface-2",
                    selected?.id === conv.id && "bg-surface-2 font-medium",
                  )}
                >
                  <span className="line-clamp-1">{conv.title ?? "New conversation"}</span>
                  <span className="text-xs text-text-muted">
                    <ScopeLabel conv={conv} titles={titles} /> · <TimeAgo iso={conv.created_at} />
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      </aside>
      <section
        aria-label="Conversation"
        className="flex min-h-0 flex-col rounded-lg border border-border p-3"
      >
        {selected ? (
          <>
            {selected.scope_document_ids.length > 0 && (
              <div className="mb-2 flex flex-wrap gap-1 text-xs">
                <span className="text-text-muted">Scope:</span>
                {selected.scope_document_ids.map((id) => (
                  <Badge key={id}>{titles.get(id) ?? "document"}</Badge>
                ))}
              </div>
            )}
            <ChatPanel key={selected.id} conversationId={selected.id} onOpenCitation={openCitation} />
          </>
        ) : conversations.isSuccess ? (
          <EmptyState
            icon={<MessagesSquare className="size-8" />}
            title="No conversations yet"
            description="Start a chat over all your documents or pick a few."
            action={
              <Button
                onClick={() => {
                  setPicking(true);
                }}
              >
                New chat
              </Button>
            }
          />
        ) : null}
      </section>
      <ScopePicker
        open={picking}
        onOpenChange={setPicking}
        onCreated={(conv) => void navigate({ to: "/chat", search: { c: conv.id } })}
      />
    </div>
  );
}

function ScopeLabel({ conv, titles }: { conv: Conversation; titles: Map<string, string> }) {
  const n = conv.scope_document_ids.length;
  if (n === 0) return <>All documents</>;
  if (n === 1) return <>{titles.get(conv.scope_document_ids[0] ?? "") ?? "1 document"}</>;
  return <>{n} documents</>;
}

function ScopePicker({
  open,
  onOpenChange,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  onCreated: (c: Conversation) => void;
}) {
  const docs = useDocuments(undefined, undefined);
  const create = useCreateConversation();
  const [filter, setFilter] = useState("");
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const ready = (docs.data ?? []).filter(
    (d) => d.status === "ready" && d.title.toLowerCase().includes(filter.toLowerCase()),
  );

  const toggle = (id: string) => {
    setChosen((s) => {
      const next = new Set(s);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const start = async () => {
    try {
      const conv = await create.mutateAsync([...chosen]);
      onOpenChange(false);
      setChosen(new Set());
      onCreated(conv);
    } catch (err) {
      toast({
        title: "Could not start the chat",
        description: err instanceof Error ? err.message : undefined,
        tone: "error",
      });
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="New chat"
      description="Choose documents to limit the answers to them, or none to use all your documents."
      footer={
        <>
          <Button
            variant="outline"
            onClick={() => {
              onOpenChange(false);
            }}
          >
            Cancel
          </Button>
          <Button disabled={create.isPending} onClick={() => void start()}>
            {chosen.size
              ? `Chat with ${String(chosen.size)} document${chosen.size > 1 ? "s" : ""}`
              : "Chat with all documents"}
          </Button>
        </>
      }
    >
      <Input
        type="search"
        aria-label="Filter documents"
        placeholder="Filter documents..."
        value={filter}
        onChange={(e) => {
          setFilter(e.target.value);
        }}
      />
      <ul className="mt-3 max-h-72 overflow-auto rounded-md border border-border">
        {docs.isPending && (
          <li className="p-3">
            <LoadingRows rows={3} />
          </li>
        )}
        {ready.length === 0 && docs.isSuccess && (
          <li className="p-3 text-sm text-text-muted">No ready documents match.</li>
        )}
        {ready.map((d) => (
          <li key={d.id} className="border-b border-border last:border-b-0">
            <label className="flex cursor-pointer items-center gap-2 px-3 py-2 text-sm hover:bg-surface-2">
              <input
                type="checkbox"
                checked={chosen.has(d.id)}
                onChange={() => {
                  toggle(d.id);
                }}
              />
              <span className="line-clamp-1">{d.title}</span>
            </label>
          </li>
        ))}
      </ul>
    </Dialog>
  );
}
