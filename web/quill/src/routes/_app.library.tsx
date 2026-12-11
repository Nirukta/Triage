import type { QuillDocument } from "@triage/api-client";
import {
  Badge,
  Button,
  ConfirmDialog,
  EmptyState,
  ErrorState,
  formatBytes,
  Input,
  LoadingRows,
  PageHeader,
  Progress,
  Select,
  Table,
  TD,
  TH,
  THead,
  TimeAgo,
  toast,
  TR,
} from "@triage/ui";
import { useQueryClient } from "@tanstack/react-query";
import { createFileRoute, Link, useNavigate } from "@tanstack/react-router";
import { FileText, LayoutGrid, Library, List, MessageSquare, Trash2, Upload } from "lucide-react";
import { type DragEvent, useEffect, useMemo, useRef, useState } from "react";

import {
  refreshDocuments,
  uploadDocument,
  useCreateConversation,
  useDeleteDocument,
  useDocuments,
} from "../api";
import { LiveProgress, LiveStatus } from "../features/library/DocumentStatus";
import { isFinal } from "../features/library/status";
import { useDebounced } from "../features/library/useDebounced";

interface LibrarySearch {
  q?: string;
  tag?: string;
  view?: "grid" | "list";
}

export const Route = createFileRoute("/_app/library")({
  validateSearch: (s: Record<string, unknown>): LibrarySearch => ({
    q: typeof s.q === "string" && s.q ? s.q : undefined,
    tag: typeof s.tag === "string" && s.tag ? s.tag : undefined,
    view: s.view === "list" ? "list" : undefined,
  }),
  component: LibraryPage,
});

const ACCEPT =
  ".pdf,.docx,.md,.markdown,.txt,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/markdown,text/plain";

interface UploadRow {
  key: string;
  name: string;
  size: number;
  progress: number;
  error: string | null;
}

function LibraryPage() {
  const search = Route.useSearch();
  const navigate = useNavigate({ from: "/library" });
  const [text, setText] = useState(search.q ?? "");
  const q = useDebounced(text, 300);
  useEffect(() => {
    if ((q || undefined) !== search.q)
      void navigate({ search: (s) => ({ ...s, q: q || undefined }), replace: true });
  }, [q, search.q, navigate]);

  const docs = useDocuments(search.q, search.tag);
  const allTags = useMemo(() => [...new Set((docs.data ?? []).flatMap((d) => d.tags))].sort(), [docs.data]);
  const view = search.view ?? "grid";
  const { uploads, onFiles } = useUploads();
  const [dragging, setDragging] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);

  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDragging(false);
    onFiles(Array.from(e.dataTransfer.files), search.tag ? [search.tag] : []);
  };

  return (
    <div
      onDragOver={(e) => {
        e.preventDefault();
        setDragging(true);
      }}
      onDragLeave={() => {
        setDragging(false);
      }}
      onDrop={onDrop}
      className={dragging ? "rounded-lg outline-2 outline-dashed outline-accent" : undefined}
    >
      <PageHeader
        icon={<Library />}
        title="Library"
        description="Your documents. Upload a file, wait until it is Ready, then ask questions about it."
        actions={
          <>
            <input
              ref={fileInput}
              type="file"
              multiple
              accept={ACCEPT}
              className="sr-only"
              aria-label="Choose files to upload"
              onChange={(e) => {
                onFiles(Array.from(e.target.files ?? []), search.tag ? [search.tag] : []);
                e.target.value = "";
              }}
            />
            <Button onClick={() => fileInput.current?.click()}>
              <Upload className="size-4" /> Upload
            </Button>
          </>
        }
      />
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <Input
          type="search"
          aria-label="Search documents"
          placeholder="Search titles..."
          className="max-w-xs"
          value={text}
          onChange={(e) => {
            setText(e.target.value);
          }}
        />
        <Select
          aria-label="Filter by tag"
          className="max-w-[12rem]"
          placeholder="All tags"
          value={search.tag ?? ""}
          options={allTags.map((t) => ({ value: t, label: t }))}
          onChange={(e) => void navigate({ search: (s) => ({ ...s, tag: e.target.value || undefined }) })}
        />
        <div className="ml-auto flex gap-1" role="group" aria-label="View">
          <Button
            variant={view === "grid" ? "secondary" : "ghost"}
            size="icon"
            aria-label="Grid view"
            aria-pressed={view === "grid"}
            onClick={() => void navigate({ search: (s) => ({ ...s, view: undefined }) })}
          >
            <LayoutGrid className="size-4" />
          </Button>
          <Button
            variant={view === "list" ? "secondary" : "ghost"}
            size="icon"
            aria-label="List view"
            aria-pressed={view === "list"}
            onClick={() => void navigate({ search: (s) => ({ ...s, view: "list" }) })}
          >
            <List className="size-4" />
          </Button>
        </div>
      </div>

      {uploads.length > 0 && (
        <ul className="mb-4 space-y-2" aria-label="Uploads">
          {uploads.map((u) => (
            <li key={u.key} className="rounded-lg border border-border bg-surface p-3 text-sm">
              <div className="flex justify-between gap-2">
                <span className="truncate font-medium">{u.name}</span>
                <span className="text-text-muted">
                  {u.error ? (
                    <span className="text-sev-critical">{u.error}</span>
                  ) : (
                    `${Math.round(u.progress)}%`
                  )}
                </span>
              </div>
              {!u.error && <Progress className="mt-2" value={u.progress} label={`Uploading ${u.name}`} />}
            </li>
          ))}
        </ul>
      )}

      {docs.data && docs.data.length > 0 && <Summary docs={docs.data} />}
      {dragging && (
        <div className="pointer-events-none mb-4 rounded-lg border border-dashed border-accent bg-accent/5 p-6 text-center text-sm font-medium text-accent">
          Drop to upload
        </div>
      )}
      {docs.isPending && <LoadingRows rows={6} />}
      {docs.isError && <ErrorState error={docs.error} onRetry={() => void docs.refetch()} />}
      {docs.data?.length === 0 &&
        (search.q || search.tag ? (
          <EmptyState
            icon={<FileText />}
            title="No documents match"
            description="Try another search or tag."
          />
        ) : (
          <button
            type="button"
            onClick={() => fileInput.current?.click()}
            className="animate-in flex w-full flex-col items-center gap-3 rounded-lg border-2 border-dashed border-border p-12 text-center transition-colors hover:border-accent hover:bg-accent/5"
          >
            <Upload className="size-6 text-text-muted" />
            <span className="font-medium">Drag files here, or click to choose</span>
            <span className="text-sm text-text-muted">
              PDF, Word, Markdown or text. Quill reads and indexes them, then you can ask questions.
            </span>
          </button>
        ))}
      {docs.data &&
        docs.data.length > 0 &&
        (view === "grid" ? <DocumentGrid docs={docs.data} /> : <DocumentTable docs={docs.data} />)}
    </div>
  );
}

function useUploads() {
  const qc = useQueryClient();
  const [uploads, setUploads] = useState<UploadRow[]>([]);
  const onFiles = (files: File[], tags: string[]) => {
    for (const file of files) {
      const key = `${file.name}-${String(Date.now())}-${String(Math.random())}`;
      setUploads((u) => [...u, { key, name: file.name, size: file.size, progress: 0, error: null }]);
      uploadDocument(file, tags, (pct) => {
        setUploads((u) => u.map((x) => (x.key === key ? { ...x, progress: pct } : x)));
      })
        .then(async () => {
          setUploads((u) => u.filter((x) => x.key !== key));
          await refreshDocuments(qc);
        })
        .catch((err: unknown) => {
          const message = err instanceof Error ? err.message : "Upload failed";
          setUploads((u) => u.map((x) => (x.key === key ? { ...x, error: message } : x)));
          toast({ title: `${file.name} was not uploaded`, description: message, tone: "error" });
          setTimeout(() => {
            setUploads((u) => u.filter((x) => x.key !== key));
          }, 8000);
        });
    }
  };
  return { uploads, onFiles };
}

function DeleteButton({ doc }: { doc: QuillDocument }) {
  const [open, setOpen] = useState(false);
  const del = useDeleteDocument();
  return (
    <>
      <Button
        variant="ghost"
        size="icon"
        aria-label={`Delete ${doc.title}`}
        onClick={() => {
          setOpen(true);
        }}
      >
        <Trash2 className="size-4" />
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        danger
        title={`Delete "${doc.title}"?`}
        description="The document, its passages and its cached answers are removed. This cannot be undone."
        confirmLabel="Delete"
        onConfirm={async () => {
          await del.mutateAsync(doc.id);
          toast({ title: `Deleted ${doc.title}`, tone: "success" });
        }}
      />
    </>
  );
}

function DocumentGrid({ docs }: { docs: QuillDocument[] }) {
  return (
    <ul className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
      {docs.map((d) => (
        <li
          key={d.id}
          className="animate-in flex flex-col rounded-lg border border-border bg-surface p-4 transition-colors hover:border-accent/60"
        >
          <div className="flex items-start justify-between gap-2">
            <Link
              to="/documents/$id"
              params={{ id: d.id }}
              className="line-clamp-2 font-medium hover:underline"
            >
              {d.title}
            </Link>
            <LiveProgress doc={d} />
          </div>
          <p className="mt-1 text-xs text-text-muted">
            {d.mime.includes("pdf") ? "PDF" : d.mime.includes("markdown") ? "Markdown" : "Text"} ·{" "}
            {formatBytes(d.bytes)}
            {d.pages ? ` · ${String(d.pages)} pages` : ""}
          </p>
          <div className="mt-2 flex flex-wrap gap-1">
            {d.tags.map((t) => (
              <Badge key={t}>{t}</Badge>
            ))}
          </div>
          <div className="mt-auto flex items-center justify-between gap-2 pt-3 text-xs text-text-muted">
            <span>
              Added <TimeAgo iso={d.created_at} />
            </span>
            <span className="flex items-center gap-1">
              <AskButton doc={d} />
              <DeleteButton doc={d} />
            </span>
          </div>
        </li>
      ))}
    </ul>
  );
}

function DocumentTable({ docs }: { docs: QuillDocument[] }) {
  return (
    <Table>
      <THead>
        <tr>
          <TH>Title</TH>
          <TH>Status</TH>
          <TH>Tags</TH>
          <TH>Size</TH>
          <TH>Added</TH>
          <TH>
            <span className="sr-only">Actions</span>
          </TH>
        </tr>
      </THead>
      <tbody>
        {docs.map((d) => (
          <TR key={d.id}>
            <TD>
              <Link to="/documents/$id" params={{ id: d.id }} className="font-medium hover:underline">
                {d.title}
              </Link>
            </TD>
            <TD>
              <LiveStatus doc={d} />
            </TD>
            <TD>
              <div className="flex flex-wrap gap-1">
                {d.tags.map((t) => (
                  <Badge key={t}>{t}</Badge>
                ))}
              </div>
            </TD>
            <TD className="tabular-nums">{formatBytes(d.bytes)}</TD>
            <TD>
              <TimeAgo iso={d.created_at} />
            </TD>
            <TD className="text-right">
              <span className="inline-flex items-center gap-1">
                <AskButton doc={d} />
                <DeleteButton doc={d} />
              </span>
            </TD>
          </TR>
        ))}
      </tbody>
    </Table>
  );
}

function Summary({ docs }: { docs: QuillDocument[] }) {
  const ready = docs.filter((d) => d.status === "ready").length;
  const working = docs.filter((d) => !isFinal(d.status)).length;
  const failed = docs.length - ready - working;
  return (
    <p className="mb-4 text-sm text-text-muted" aria-live="polite">
      {docs.length} document{docs.length === 1 ? "" : "s"} · {ready} ready
      {working > 0 && ` · ${String(working)} being processed`}
      {failed > 0 && ` · ${String(failed)} could not be read`}
    </p>
  );
}

/** Starts a chat limited to this document. */
function AskButton({ doc }: { doc: QuillDocument }) {
  const create = useCreateConversation();
  const navigate = useNavigate();
  if (doc.status !== "ready") return null;
  return (
    <Button
      variant="outline"
      size="sm"
      disabled={create.isPending}
      aria-label={`Ask about ${doc.title}`}
      onClick={() => {
        void create
          .mutateAsync([doc.id])
          .then((conv) => navigate({ to: "/chat", search: { c: conv.id } }))
          .catch((err: unknown) => {
            toast({
              title: "Could not start the chat",
              description: err instanceof Error ? err.message : undefined,
              tone: "error",
            });
          });
      }}
    >
      <MessageSquare className="size-3.5" /> Ask
    </Button>
  );
}
