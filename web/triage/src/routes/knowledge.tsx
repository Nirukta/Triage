import type { KnowledgeItem } from "@triage/api-client";
import {
  EmptyState,
  ErrorState,
  Input,
  LoadingRows,
  MarkdownView,
  PageHeader,
  Sheet,
  Tabs,
  TabsList,
  TabsTrigger,
  TimeAgo,
} from "@triage/ui";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { BookOpen } from "lucide-react";
import { useEffect, useState } from "react";

import { useKnowledge, useKnowledgeItem } from "../api";

const KINDS = [
  { value: "runbook", label: "Runbooks" },
  { value: "incident", label: "Past incidents" },
  { value: "architecture", label: "Architecture" },
] as const;

interface KnowledgeSearch {
  kind?: string;
  q?: string;
  item?: string;
}

export const Route = createFileRoute("/knowledge")({
  validateSearch: (s: Record<string, unknown>): KnowledgeSearch => ({
    kind: typeof s.kind === "string" ? s.kind : undefined,
    q: typeof s.q === "string" && s.q ? s.q : undefined,
    item: typeof s.item === "string" ? s.item : undefined,
  }),
  component: KnowledgePage,
});

function KnowledgePage() {
  const search = Route.useSearch();
  const navigate = useNavigate({ from: "/knowledge" });
  const kind = search.kind ?? "runbook";
  const [text, setText] = useState(search.q ?? "");
  useEffect(() => {
    const t = setTimeout(() => {
      if ((text || undefined) !== search.q)
        void navigate({ search: (s) => ({ ...s, q: text || undefined }), replace: true });
    }, 300);
    return () => {
      clearTimeout(t);
    };
  }, [text, search.q, navigate]);
  const items = useKnowledge(kind, search.q ?? "");

  return (
    <div>
      <PageHeader
        title="Knowledge"
        description="What the agents can recall: runbooks, reviewed postmortems and architecture notes."
      />
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <Tabs value={kind} onValueChange={(v) => void navigate({ search: (s) => ({ ...s, kind: v }) })}>
          <TabsList>
            {KINDS.map((k) => (
              <TabsTrigger key={k.value} value={k.value}>
                {k.label}
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
        <Input
          type="search"
          aria-label="Search knowledge"
          placeholder="Search..."
          className="max-w-xs"
          value={text}
          onChange={(e) => {
            setText(e.target.value);
          }}
        />
      </div>
      {items.isPending && <LoadingRows rows={5} />}
      {items.isError && <ErrorState error={items.error} onRetry={() => void items.refetch()} />}
      {items.data?.items.length === 0 && (
        <EmptyState
          icon={<BookOpen className="size-8" />}
          title="Nothing here yet"
          description={search.q ? "Try other words." : "Run `make index-knowledge` to load runbooks."}
        />
      )}
      <ul className="grid gap-3 md:grid-cols-2">
        {items.data?.items.map((k) => (
          <li key={k.id}>
            <button
              type="button"
              onClick={() => void navigate({ search: (s) => ({ ...s, item: k.id }) })}
              className="h-full w-full rounded-lg border border-border bg-surface p-4 text-left hover:border-accent"
            >
              <p className="font-medium">{k.title}</p>
              <p className="mt-1 line-clamp-3 text-sm text-text-muted">{k.text_excerpt}</p>
              <p className="mt-2 text-xs text-text-muted">
                <TimeAgo iso={k.created_at} />
              </p>
            </button>
          </li>
        ))}
      </ul>
      <KnowledgeDrawer
        id={search.item ?? null}
        onClose={() => void navigate({ search: (s) => ({ ...s, item: undefined }) })}
      />
    </div>
  );
}

function KnowledgeDrawer({ id, onClose }: { id: string | null; onClose: () => void }) {
  const item = useKnowledgeItem(id);
  const data: KnowledgeItem | undefined = item.data;
  return (
    <Sheet
      open={Boolean(id)}
      onOpenChange={(o) => {
        if (!o) onClose();
      }}
      title={data?.title ?? "Knowledge item"}
      description={data ? KINDS.find((k) => k.value === data.kind)?.label : undefined}
    >
      {item.isPending && <LoadingRows rows={6} />}
      {item.isError && <ErrorState error={item.error} onRetry={() => void item.refetch()} />}
      {data && (
        <div className="space-y-6">
          <MarkdownView markdown={data.text ?? ""} />
          <div>
            <h3 className="mb-2 text-sm font-medium">Retrieved by</h3>
            {data.retrieved_by && data.retrieved_by.length > 0 ? (
              <ul className="space-y-1 text-sm">
                {data.retrieved_by.map((r) => (
                  <li key={r.id}>
                    <Link to="/incidents/$id" params={{ id: r.id }} className="text-accent hover:underline">
                      {r.human_id}
                    </Link>{" "}
                    {r.title}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-sm text-text-muted">No investigation has used this item yet.</p>
            )}
          </div>
        </div>
      )}
    </Sheet>
  );
}
