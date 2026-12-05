import { Button } from "@triage/ui";
import { createFileRoute } from "@tanstack/react-router";

export const Route = createFileRoute("/")({
  component: Landing,
});

/** Placeholder until the real landing page is built. */
function Landing() {
  return (
    <main className="mx-auto flex max-w-2xl flex-col gap-4 px-4 py-16">
      <h1 className="text-xl font-semibold">Quill</h1>
      <p className="text-text-muted">Upload documents and ask questions with cited answers.</p>
      <div>
        <Button asChild>
          <a href="/api/auth/login">Sign in with GitHub</a>
        </Button>
      </div>
    </main>
  );
}
