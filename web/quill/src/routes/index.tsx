import { Button, Skeleton, ThemeToggle } from "@triage/ui";
import { createFileRoute, Navigate } from "@tanstack/react-router";
import { Feather, FileUp, MessageSquareQuote, MousePointerClick } from "lucide-react";

import { API, useMe } from "../api";

export const Route = createFileRoute("/")({
  component: Landing,
});

const STEPS = [
  {
    icon: FileUp,
    title: "Upload your files",
    text: "PDF, Word, Markdown or text. Quill reads and indexes them in a minute or two.",
  },
  {
    icon: MessageSquareQuote,
    title: "Ask in plain words",
    text: "Quill answers only from your files. If they do not say, it tells you instead of guessing.",
  },
  {
    icon: MousePointerClick,
    title: "Check the source",
    text: "Every claim has a numbered source. Click it to see the exact passage highlighted.",
  },
];

function Landing() {
  const me = useMe();
  if (me.data?.id) return <Navigate to="/library" />;
  return (
    <div className="mx-auto flex min-h-screen max-w-5xl flex-col px-4">
      <header className="flex h-16 items-center justify-between">
        <span className="inline-flex items-center gap-2 font-mono text-sm font-medium tracking-[0.18em] uppercase">
          <Feather className="size-4 text-accent" /> Quill
        </span>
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
        <section aria-labelledby="how">
          <h2 id="how" className="mb-4 font-mono text-[11px] tracking-wider text-text-muted uppercase">
            How it works
          </h2>
          <ol className="grid gap-4 sm:grid-cols-3">
            {STEPS.map(({ icon: Icon, title, text }, i) => (
              <li
                key={title}
                style={{ animationDelay: `${String(i * 80)}ms` }}
                className="animate-in relative rounded-lg border border-border bg-surface p-5 transition-colors hover:border-accent/60"
              >
                <span className="absolute top-4 right-4 font-mono text-xs text-text-muted">
                  {String(i + 1).padStart(2, "0")}
                </span>
                <Icon className="size-5 text-accent" aria-hidden />
                <h3 className="mt-3 font-medium">{title}</h3>
                <p className="mt-1 text-sm text-text-muted">{text}</p>
              </li>
            ))}
          </ol>
        </section>
      </main>
    </div>
  );
}
