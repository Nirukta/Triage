import { createFileRoute } from "@tanstack/react-router";

export const Route = createFileRoute("/")({
  component: Overview,
});

/** Placeholder until the command center overview is built. */
function Overview() {
  return (
    <main className="mx-auto flex max-w-2xl flex-col gap-4 px-4 py-16">
      <h1 className="text-xl font-semibold">Triage</h1>
      <p className="text-text-muted">
        Incident command center: detection, investigation and safe remediation.
      </p>
    </main>
  );
}
