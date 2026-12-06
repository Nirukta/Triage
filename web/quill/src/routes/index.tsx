import { Button, Skeleton, ThemeToggle } from "@triage/ui";
import { createFileRoute, Navigate } from "@tanstack/react-router";
import { FileSearch, MessageSquareQuote, ShieldCheck } from "lucide-react";

import { API, useMe } from "../api";

export const Route = createFileRoute("/")({
  component: Landing,
});

const FEATURES = [
  {
    icon: FileSearch,
    title: "Your documents, searchable",
    text: "Upload PDFs, Markdown or text. Quill splits and indexes them for search by meaning and by keyword.",
  },
  {
    icon: MessageSquareQuote,
    title: "Answers with citations",
    text: "Every claim links to the passage it came from, so you can check it in one click.",
  },
  {
    icon: ShieldCheck,
    title: "Says when it does not know",
    text: "If your documents do not contain the answer, Quill tells you instead of guessing.",
  },
];

function Landing() {
  const me = useMe();
  if (me.data?.id) return <Navigate to="/library" />;
  return (
    <div className="mx-auto flex min-h-screen max-w-5xl flex-col px-4">
      <header className="flex h-16 items-center justify-between">
        <span className="text-base font-semibold">Quill</span>
        <ThemeToggle />
      </header>
      <main id="main" className="flex flex-1 flex-col justify-center gap-10 py-12">
        <div className="max-w-2xl">
          <h1 className="text-xl font-semibold sm:text-[2.25rem] sm:leading-tight">
            Ask your documents. Get answers you can check.
          </h1>
          <p className="mt-4 text-base text-text-muted">
            Quill answers questions from the files you upload and cites every source passage.
          </p>
          <div className="mt-6">
            {me.isPending ? (
              <Skeleton className="h-10 w-48" />
            ) : (
              <Button asChild size="lg">
                <a href={`${API}/auth/login?next=/quill/library`}>Sign in with GitHub</a>
              </Button>
            )}
          </div>
        </div>
        <div className="grid gap-4 sm:grid-cols-3">
          {FEATURES.map(({ icon: Icon, title, text }) => (
            <div key={title} className="rounded-lg border border-border bg-surface p-5">
              <Icon className="size-5 text-accent" aria-hidden />
              <h2 className="mt-3 font-medium">{title}</h2>
              <p className="mt-1 text-sm text-text-muted">{text}</p>
            </div>
          ))}
        </div>
      </main>
    </div>
  );
}
