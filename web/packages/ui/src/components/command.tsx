/** ⌘K command palette (cmdk). Apps pass their own commands. */
import * as DialogPrimitive from "@radix-ui/react-dialog";
import { Command } from "cmdk";
import { useEffect, useState } from "react";

export interface PaletteCommand {
  id: string;
  label: string;
  group?: string;
  hint?: string;
  run: () => void;
}

export function useHotkey(
  key: string,
  handler: (e: KeyboardEvent) => void,
  options: { meta?: boolean; enabled?: boolean } = {},
): void {
  const { meta = false, enabled = true } = options;
  useEffect(() => {
    if (!enabled) return;
    const listener = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const typing =
        target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable);
      if (
        meta
          ? (e.metaKey || e.ctrlKey) && e.key.toLowerCase() === key
          : !typing && !e.metaKey && !e.ctrlKey && !e.altKey && e.key === key
      ) {
        handler(e);
      }
    };
    window.addEventListener("keydown", listener);
    return () => {
      window.removeEventListener("keydown", listener);
    };
  }, [key, handler, meta, enabled]);
}

export function CommandPalette({ commands }: { commands: PaletteCommand[] }) {
  const [open, setOpen] = useState(false);
  useHotkey(
    "k",
    (e) => {
      e.preventDefault();
      setOpen((o) => !o);
    },
    { meta: true },
  );
  const groups = [...new Set(commands.map((c) => c.group ?? "Go to"))];
  return (
    <DialogPrimitive.Root open={open} onOpenChange={setOpen}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="fixed inset-0 z-40 bg-black/40" />
        <DialogPrimitive.Content className="fixed top-24 left-1/2 z-50 w-[min(92vw,32rem)] -translate-x-1/2 overflow-hidden rounded-lg border border-border bg-bg shadow-xl">
          <DialogPrimitive.Title className="sr-only">Command palette</DialogPrimitive.Title>
          <DialogPrimitive.Description className="sr-only">
            Search pages and actions
          </DialogPrimitive.Description>
          <Command label="Command palette" className="text-sm">
            <Command.Input
              autoFocus
              placeholder="Type a command or search..."
              className="h-11 w-full border-b border-border bg-bg px-4 outline-none"
            />
            <Command.List className="max-h-80 overflow-auto p-1">
              <Command.Empty className="p-4 text-text-muted">No results.</Command.Empty>
              {groups.map((g) => (
                <Command.Group
                  key={g}
                  heading={g}
                  className="px-1 py-1 text-xs text-text-muted [&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:py-1"
                >
                  {commands
                    .filter((c) => (c.group ?? "Go to") === g)
                    .map((c) => (
                      <Command.Item
                        key={c.id}
                        value={`${c.label} ${c.hint ?? ""}`}
                        onSelect={() => {
                          setOpen(false);
                          c.run();
                        }}
                        className="flex cursor-pointer items-center justify-between rounded-md px-2 py-2 text-sm text-text data-[selected=true]:bg-surface-2"
                      >
                        <span>{c.label}</span>
                        {c.hint && <span className="text-xs text-text-muted">{c.hint}</span>}
                      </Command.Item>
                    ))}
                </Command.Group>
              ))}
            </Command.List>
          </Command>
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}
