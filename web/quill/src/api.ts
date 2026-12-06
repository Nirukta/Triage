/** Quill API client and TanStack Query hooks. */
import {
  type Conversation,
  createClient,
  type DocumentList,
  type Me,
  type QuillDocument,
  type QuillMessage,
  readCookie,
  type Usage,
} from "@triage/api-client";
import { keepPreviousData, QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

export const API = "/quill/api";

export const client = createClient({
  csrfCookie: "quill_csrf",
  loginUrl: `${API}/auth/login`,
  noRedirect: (path) => path.endsWith("/auth/me"),
});

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 15_000,
      retry: (count, err) =>
        count < 2 && !(err instanceof Error && "status" in err && (err as { status: number }).status < 500),
    },
  },
});

export const keys = {
  me: ["me"] as const,
  documents: (q?: string, tag?: string) => ["documents", q ?? "", tag ?? ""] as const,
  document: (id: string) => ["document", id] as const,
  conversations: ["conversations"] as const,
  messages: (id: string) => ["messages", id] as const,
  usage: ["usage"] as const,
};

export function useMe() {
  return useQuery({
    queryKey: keys.me,
    queryFn: async (): Promise<Me | null> => {
      try {
        return await client.request<Me>(`${API}/auth/me`);
      } catch (err) {
        if (err instanceof Error && "status" in err && (err as { status: number }).status === 401)
          return null;
        throw err;
      }
    },
    staleTime: 60_000,
  });
}

export function useDocuments(q?: string, tag?: string) {
  return useQuery({
    queryKey: keys.documents(q, tag),
    queryFn: async ({ signal }) => {
      // Pages of 50: follow the cursor so the library shows everything (the demo corpus is ~50).
      const items: QuillDocument[] = [];
      let cursor: string | null | undefined;
      for (let i = 0; i < 10; i++) {
        const page = await client.request<DocumentList>(`${API}/documents`, {
          query: { q, tag, cursor },
          signal,
        });
        items.push(...page.items);
        cursor = page.next_cursor;
        if (!cursor) break;
      }
      return items;
    },
    placeholderData: keepPreviousData,
  });
}

export function useDocument(id: string) {
  return useQuery({
    queryKey: keys.document(id),
    queryFn: () => client.request<QuillDocument>(`${API}/documents/${id}`),
  });
}

export function useConversations() {
  return useQuery({
    queryKey: keys.conversations,
    queryFn: () => client.request<Conversation[]>(`${API}/conversations`),
  });
}

export function useMessages(conversationId: string | undefined) {
  return useQuery({
    queryKey: keys.messages(conversationId ?? ""),
    queryFn: () => client.request<QuillMessage[]>(`${API}/conversations/${conversationId ?? ""}/messages`),
    enabled: Boolean(conversationId),
  });
}

export function useUsage() {
  return useQuery({ queryKey: keys.usage, queryFn: () => client.request<Usage>(`${API}/usage`) });
}

export function useCreateConversation() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (scope: string[]) =>
      client.request<Conversation>(`${API}/conversations`, { json: { scope_document_ids: scope } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.conversations }),
  });
}

export function useDeleteDocument() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => client.request<undefined>(`${API}/documents/${id}`, { method: "DELETE" }),
    onSuccess: () => refreshDocuments(qc),
  });
}

export function sendFeedback(messageId: string, rating: 1 | -1, reason?: string) {
  return client.request<undefined>(`${API}/messages/${messageId}/feedback`, {
    json: { rating, reason: reason || null },
  });
}

/** Multipart upload with progress (XHR: fetch has no upload progress). */
export function uploadDocument(
  file: File,
  tags: string[],
  onProgress: (pct: number) => void,
): Promise<QuillDocument> {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    form.append("file", file);
    for (const t of tags) form.append("tags[]", t);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API}/documents`);
    xhr.withCredentials = true;
    const csrf = readCookie("quill_csrf");
    if (csrf) xhr.setRequestHeader("X-CSRF-Token", csrf);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress((e.loaded / e.total) * 100);
    };
    xhr.onload = () => {
      let body: unknown;
      try {
        body = JSON.parse(xhr.responseText) as unknown;
      } catch {
        body = null;
      }
      if (xhr.status >= 200 && xhr.status < 300) resolve(body as QuillDocument);
      else {
        const message =
          typeof body === "object" && body !== null && "error" in body
            ? (body as { error: { message: string } }).error.message
            : `Upload failed (${xhr.status})`;
        reject(new Error(message));
      }
    };
    xhr.onerror = () => {
      reject(new Error("Network error during upload"));
    };
    xhr.send(form);
  });
}

/**
 * Refetch the library after a change. A first load that is still paging started before the
 * change, so it is cancelled first: invalidating alone would join that in-flight fetch (a query
 * with no data yet is deduplicated, not restarted) and the new document would never appear.
 */
export async function refreshDocuments(qc: QueryClient): Promise<void> {
  await qc.cancelQueries({ queryKey: ["documents"] });
  await qc.invalidateQueries({ queryKey: ["documents"] });
}
