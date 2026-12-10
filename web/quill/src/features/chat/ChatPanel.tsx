/** Messages of one conversation with a streaming composer (used by /chat and /documents/$id). */
import { type ChatDone, type Citation, type QuillMessage, useSSEStream } from "@triage/api-client";
import { Button, EmptyState, ErrorState, LoadingRows, Popover, Textarea, toast } from "@triage/ui";
import { useQueryClient } from "@tanstack/react-query";
import { Check, Copy, MessageSquare, Send, Square, ThumbsDown, ThumbsUp } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { API, client, keys, sendFeedback, useMessages } from "../../api";
import { AnswerText } from "./citations";

export const SLOW_TTFT_MS = 5000;

interface Pending {
  question: string;
  answer: string;
  citations: Citation[];
  error: string | null;
  firstTokenAt: number | null;
}

export function ChatPanel({
  conversationId,
  onOpenCitation,
  placeholder,
  suggestions = [],
  autoAsk,
  onAutoAsked,
}: {
  conversationId: string;
  onOpenCitation?: (c: Citation) => void;
  placeholder?: string;
  /** Example questions shown while the conversation is empty; clicking one asks it. */
  suggestions?: string[];
  /** A question to ask as soon as the conversation opens (from a suggestion elsewhere). */
  autoAsk?: string;
  onAutoAsked?: () => void;
}) {
  const qc = useQueryClient();
  const messages = useMessages(conversationId);
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState<Pending | null>(null);
  const [slow, setSlow] = useState(false);
  const bottom = useRef<HTMLDivElement>(null);

  const stream = useSSEStream(client, (event, data) => {
    setPending((p) => {
      if (!p) return p;
      if (event === "token") {
        const text = typeof data === "object" && data !== null && "text" in data ? String(data.text) : "";
        return { ...p, answer: p.answer + text, firstTokenAt: p.firstTokenAt ?? Date.now() };
      }
      if (event === "done") return { ...p, citations: (data as ChatDone).citations ?? [] };
      if (event === "error") {
        const message =
          typeof data === "object" && data !== null && "message" in data
            ? String(data.message)
            : "The answer failed";
        return { ...p, error: message };
      }
      return p;
    });
  });

  const streaming = stream.status === "streaming";

  const waiting = streaming && !pending?.firstTokenAt;
  useEffect(() => {
    if (!waiting) return;
    const t = setTimeout(() => {
      setSlow(true);
    }, SLOW_TTFT_MS);
    return () => {
      clearTimeout(t);
      setSlow(false);
    };
  }, [waiting]);

  useEffect(() => {
    if (stream.status === "done" || stream.status === "error") {
      void qc.invalidateQueries({ queryKey: keys.messages(conversationId) }).then(() => {
        setPending((p) => (p?.error ? p : null));
      });
      void qc.invalidateQueries({ queryKey: keys.conversations });
      if (stream.error)
        toast({ title: "The answer failed", description: stream.error.message, tone: "error" });
    }
  }, [stream.status, stream.error, qc, conversationId]);

  useEffect(() => {
    bottom.current?.scrollIntoView({ block: "end", behavior: "smooth" });
  }, [messages.data?.length, pending?.answer]);

  const send = (text?: string) => {
    const question = (text ?? draft).trim();
    if (!question || streaming) return;
    setDraft("");
    setPending({ question, answer: "", citations: [], error: null, firstTokenAt: null });
    void stream.start(`${API}/conversations/${conversationId}/messages`, { content: question });
  };

  const asked = useRef(false);
  useEffect(() => {
    if (!autoAsk || asked.current || !messages.isSuccess || messages.data.length > 0) return;
    asked.current = true;
    send(autoAsk);
    onAutoAsked?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- runs once when the empty conversation loads
  }, [autoAsk, messages.isSuccess]);

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex-1 space-y-4 overflow-auto p-1" aria-live="polite">
        {messages.isPending && <LoadingRows rows={3} />}
        {messages.isError && <ErrorState error={messages.error} onRetry={() => void messages.refetch()} />}
        {messages.data?.length === 0 && !pending && (
          <EmptyState
            icon={<MessageSquare />}
            title="Ask a question"
            description="Quill answers only from your documents and links every claim to its source passage."
            action={
              suggestions.length > 0 ? (
                <div className="flex max-w-xl flex-wrap justify-center gap-2">
                  {suggestions.map((q) => (
                    <button
                      key={q}
                      type="button"
                      onClick={() => {
                        send(q);
                      }}
                      className="rounded-sm border border-border bg-surface px-3 py-1.5 text-left text-sm transition-colors hover:border-accent hover:text-text"
                    >
                      {q}
                    </button>
                  ))}
                </div>
              ) : undefined
            }
          />
        )}
        {messages.data?.map((m) => (
          <MessageBubble key={m.id} message={m} onOpenCitation={onOpenCitation} />
        ))}
        {pending && (
          <>
            <UserBubble text={pending.question} />
            {waiting && !pending.error && (
              <p className="flex items-center gap-2 text-sm text-text-muted" role="status">
                <span aria-hidden className="inline-block h-3.5 w-1.5 animate-pulse bg-accent" />
                Searching your documents…
              </p>
            )}
            <article
              aria-label="Answer"
              aria-busy={streaming}
              className="rounded-lg border border-border bg-surface p-3 text-sm"
            >
              {pending.error ? (
                <p className="text-sev-critical">{pending.error}</p>
              ) : (
                <>
                  <AnswerText text={pending.answer} citations={pending.citations} onOpen={onOpenCitation} />
                  {streaming && (
                    <span
                      className="ml-0.5 inline-block h-4 w-2 animate-pulse bg-text align-middle"
                      aria-hidden
                    />
                  )}
                </>
              )}
            </article>
          </>
        )}
        <div ref={bottom} />
      </div>
      {slow && waiting && (
        <div
          role="status"
          className="mb-2 rounded-md border border-sev-warning/50 bg-sev-warning/10 px-3 py-2 text-sm"
        >
          The assistant is responding slowly.
        </div>
      )}
      <form
        className="mt-2 flex flex-wrap items-end gap-2 border-t border-border pt-3"
        onSubmit={(e) => {
          e.preventDefault();
          send();
        }}
      >
        <Textarea
          aria-label="Question"
          value={draft}
          maxLength={4000}
          placeholder={placeholder ?? "Ask about your documents..."}
          className="min-h-11 flex-1 resize-none"
          rows={2}
          onChange={(e) => {
            setDraft(e.target.value);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              send();
            }
          }}
        />
        {streaming ? (
          <Button type="button" variant="outline" size="icon" aria-label="Stop" onClick={stream.cancel}>
            <Square className="size-4" />
          </Button>
        ) : (
          <Button type="submit" size="icon" aria-label="Send" disabled={!draft.trim()}>
            <Send className="size-4" />
          </Button>
        )}
        <p className="w-full text-xs text-text-muted">Enter to send · Shift + Enter for a new line</p>
      </form>
    </div>
  );
}

function UserBubble({ text }: { text: string }) {
  return (
    <div className="ml-auto max-w-[85%] rounded-md border border-border bg-surface-2 px-3 py-2 text-sm whitespace-pre-wrap">
      {text}
    </div>
  );
}

function MessageBubble({
  message,
  onOpenCitation,
}: {
  message: QuillMessage;
  onOpenCitation?: ((c: Citation) => void) | undefined;
}) {
  if (message.role === "user") return <UserBubble text={message.content} />;
  return (
    <article aria-label="Answer" className="group rounded-lg border border-border bg-surface p-3 text-sm">
      <AnswerText text={message.content} citations={message.citations} onOpen={onOpenCitation} />
      <MessageActions message={message} />
    </article>
  );
}

function MessageActions({ message }: { message: QuillMessage }) {
  const [copied, setCopied] = useState(false);
  const [rated, setRated] = useState<1 | -1 | null>(null);
  const [reasonOpen, setReasonOpen] = useState(false);
  const [reason, setReason] = useState("");

  const rate = async (rating: 1 | -1, why?: string) => {
    try {
      await sendFeedback(message.id, rating, why);
      setRated(rating);
      toast({ title: "Thanks for the feedback", tone: "success", durationMs: 2500 });
    } catch (err) {
      toast({
        title: "Feedback not saved",
        description: err instanceof Error ? err.message : undefined,
        tone: "error",
      });
    }
  };

  return (
    <div className="mt-2 flex items-center gap-1 text-text-muted">
      <Button
        variant="ghost"
        size="icon"
        className="size-7"
        aria-label="Copy answer"
        onClick={() => {
          void navigator.clipboard.writeText(message.content).then(() => {
            setCopied(true);
            setTimeout(() => {
              setCopied(false);
            }, 1500);
          });
        }}
      >
        {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}
      </Button>
      <Button
        variant="ghost"
        size="icon"
        className="size-7"
        aria-label="Good answer"
        aria-pressed={rated === 1}
        onClick={() => void rate(1)}
      >
        <ThumbsUp className={rated === 1 ? "size-3.5 text-status-resolved" : "size-3.5"} />
      </Button>
      <Popover
        open={reasonOpen}
        onOpenChange={setReasonOpen}
        trigger={
          <Button
            variant="ghost"
            size="icon"
            className="size-7"
            aria-label="Bad answer"
            aria-pressed={rated === -1}
          >
            <ThumbsDown className={rated === -1 ? "size-3.5 text-sev-critical" : "size-3.5"} />
          </Button>
        }
      >
        <form
          onSubmit={(e) => {
            e.preventDefault();
            setReasonOpen(false);
            void rate(-1, reason.trim() || undefined);
          }}
        >
          <label className="text-xs font-medium" htmlFor={`reason-${message.id}`}>
            What was wrong? (optional)
          </label>
          <Textarea
            id={`reason-${message.id}`}
            className="mt-1 min-h-16 text-xs"
            maxLength={500}
            value={reason}
            onChange={(e) => {
              setReason(e.target.value);
            }}
          />
          <div className="mt-2 flex justify-end">
            <Button size="sm" type="submit">
              Send
            </Button>
          </div>
        </form>
      </Popover>
      {message.cache_hit && <span className="ml-2 text-xs">cached</span>}
    </div>
  );
}
