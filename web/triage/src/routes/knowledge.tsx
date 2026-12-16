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
import { appName, useSelectedApp } from "../features/apps";
import { cleanExcerpt } from "../features/plain";

const KINDS = [
  { value: "runbook", label: "Runbooks", help: "Step-by-step guides for known problems." },
  { value: "incident", label: "Past incidents", help: "Reviewed postmortems the agents learn from." },
  {
    value: "architecture",
    label: "Architecture",
    help: "How the app is built, so agents know where to look.",
  },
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
  const app = useSelectedApp();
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
        icon={<BookOpen />}
        title="Knowledge"
        description="What the agents can look up while investigating. Click a card to read it in full."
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
      <p className="-mt-2 mb-4 text-sm text-text-muted">
        {KINDS.find((k) => k.value === kind)?.help.replace("the app", appName(app, "the app"))}
      </p>
      {items.isPending && <LoadingRows rows={5} />}
      {items.isError && <ErrorState error={items.error} onRetry={() => void items.refetch()} />}
      {items.data?.items.length === 0 && (
        <EmptyState
          icon={<BookOpen className="size-8" />}
          title="Nothing here yet"
          description={search.q ? "Try other words." : "Nothing of this kind has been added yet."}
        />
      )}
      <ul className="grid gap-3 md:grid-cols-2">
        {items.data?.items.map((k) => (
          <li key={k.id}>
            <button
              type="button"
              onClick={() => void navigate({ search: (s) => ({ ...s, item: k.id }) })}
              className="group flex h-full w-full flex-col rounded-lg border border-border bg-surface p-4 text-left transition-colors hover:border-accent"
            >
              <KnowledgePreview title={k.title} text={k.text_excerpt ?? ""} />
              <p className="mt-auto flex items-center justify-between pt-3 text-xs text-text-muted">
                <span>
                  Added <TimeAgo iso={k.created_at} />
                </span>
                <span className="text-accent opacity-0 transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100">
                  Read →
                </span>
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

function KnowledgePreview({ title, text }: { title: string; text: string }) {
  const { component, preview } = cleanExcerpt(text, title);
  return (
    <>
      <p className="font-medium">{title}</p>
      {component && (
        <span className="mt-1.5 inline-block w-fit rounded bg-surface-2 px-1.5 py-0.5 text-xs text-text-muted">
          {component}
        </span>
      )}
      <p className="mt-1.5 line-clamp-2 text-sm text-text-muted">{preview}</p>
    </>
  );
}
