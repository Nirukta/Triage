import {
  Button,
  EmptyState,
  ErrorState,
  LoadingRows,
  MarkdownView,
  PageHeader,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  Textarea,
  TimeAgo,
  toast,
} from "@triage/ui";
import { createFileRoute, Link } from "@tanstack/react-router";
import { ArrowLeft, Download, FileText, Printer } from "lucide-react";
import { useState } from "react";

import { hasRole, useIncident, useMe, usePostmortem, useReviewPostmortem, useSavePostmortem } from "../api";

export const Route = createFileRoute("/incidents/$id/postmortem")({
  component: PostmortemPage,
});

function download(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/markdown" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

function PostmortemPage() {
  const { id } = Route.useParams();
  const me = useMe();
  const incident = useIncident(id);
  const pm = usePostmortem(id);
  const save = useSavePostmortem(id);
  const review = useReviewPostmortem(id);
  const [draft, setDraft] = useState<string | null>(null);
  const canEdit = hasRole(me.data, "approver");

  if (pm.isPending || incident.isPending) return <LoadingRows rows={8} />;
  if (pm.isError) return <ErrorState error={pm.error} onRetry={() => void pm.refetch()} />;
  const back = (
    <Button asChild variant="outline" size="sm" className="print:hidden">
      <Link to="/incidents/$id" params={{ id }}>
        <ArrowLeft className="size-4" /> Investigation
      </Link>
    </Button>
  );
  if (!pm.data) {
    return (
      <div>
        <PageHeader title="Postmortem" actions={back} />
        <EmptyState
          icon={<FileText className="size-8" />}
          title="No postmortem yet"
          description="Triage drafts one after the incident is resolved."
        />
      </div>
    );
  }
  const text = draft ?? pm.data.markdown;
  const dirty = draft !== null && draft !== pm.data.markdown;
  const human = incident.data?.human_id ?? "incident";

  return (
    <div className="postmortem">
      <PageHeader
        title={`Postmortem · ${human}`}
        description={
          pm.data.reviewed_at ? (
            <>
              Reviewed by {pm.data.reviewed_by ?? "an approver"} <TimeAgo iso={pm.data.reviewed_at} />
            </>
          ) : (
            "Draft: not reviewed yet"
          )
        }
        actions={
          <div className="flex flex-wrap gap-2 print:hidden">
            {back}
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                download(`${human}-postmortem.md`, text);
              }}
            >
              <Download className="size-4" /> Export .md
            </Button>
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                window.print();
              }}
            >
              <Printer className="size-4" /> Print
            </Button>
            {canEdit && (
              <>
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={!dirty || save.isPending}
                  onClick={() =>
                    void save.mutateAsync(text).then(
                      () => {
                        setDraft(null);
                        toast({ title: "Postmortem saved", tone: "success" });
                      },
                      (err: unknown) => {
                        toast({
                          title: "Not saved",
                          description: err instanceof Error ? err.message : undefined,
                          tone: "error",
                        });
                      },
                    )
                  }
                >
                  Save
                </Button>
                <Button
                  size="sm"
                  disabled={dirty || review.isPending || Boolean(pm.data.reviewed_at)}
                  onClick={() =>
                    void review.mutateAsync().then(
                      () => {
                        toast({ title: "Marked reviewed: added to the knowledge base", tone: "success" });
                      },
                      (err: unknown) => {
                        toast({
                          title: "Not marked reviewed",
                          description: err instanceof Error ? err.message : undefined,
                          tone: "error",
                        });
                      },
                    )
                  }
                >
                  Mark reviewed
                </Button>
              </>
            )}
          </div>
        }
      />
      {canEdit ? (
        <Tabs defaultValue="preview">
          <TabsList className="print:hidden">
            <TabsTrigger value="edit">Edit</TabsTrigger>
            <TabsTrigger value="preview">Preview</TabsTrigger>
          </TabsList>
          <TabsContent value="edit">
            <Textarea
              aria-label="Postmortem Markdown"
              className="min-h-[60vh] font-mono text-xs"
              value={text}
              onChange={(e) => {
                setDraft(e.target.value);
              }}
            />
          </TabsContent>
          <TabsContent value="preview">
            <MarkdownView
              markdown={text}
              className="rounded-lg border border-border p-6 print:border-0 print:p-0"
            />
          </TabsContent>
        </Tabs>
      ) : (
        <MarkdownView
          markdown={text}
          className="rounded-lg border border-border p-6 print:border-0 print:p-0"
        />
      )}
    </div>
  );
}
