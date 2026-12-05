/** Triage API client and TanStack Query hooks. */
import {
  ApiError,
  type ChaosStatus,
  createClient,
  type EvalRun,
  type EvalRunDetail,
  type EvidenceItem,
  type Incident,
  type IncidentDetail,
  type Integrations,
  type KnowledgeItem,
  type Me,
  type Overview,
  type Page,
  type Postmortem,
  type StepEvent,
  type TriageSettings,
  type TriageUser,
} from "@triage/api-client";
import { keepPreviousData, QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

export const API = "/api";

export const client = createClient({
  csrfCookie: "triage_csrf",
  loginUrl: `${API}/auth/login`,
  // Anonymous demo visitors may read; only writes should send them to the login page.
  noRedirect: (path) => path.endsWith("/auth/me"),
});

const noRetryOn4xx = (count: number, err: unknown) =>
  count < 2 && !(err instanceof ApiError && err.status < 500);

export const queryClient = new QueryClient({
  defaultOptions: { queries: { staleTime: 15_000, retry: noRetryOn4xx } },
});

export interface IncidentFilters {
  status?: string;
  severity?: string;
  service?: string;
  from?: string;
  to?: string;
  cursor?: string;
}

export const keys = {
  me: ["me"] as const,
  overview: ["overview"] as const,
  incidents: (f: IncidentFilters) => ["incidents", f] as const,
  incident: (id: string) => ["incident", id] as const,
  steps: (id: string) => ["steps", id] as const,
  evidence: (id: string) => ["evidence", id] as const,
  postmortem: (id: string) => ["postmortem", id] as const,
  replays: ["replays"] as const,
  knowledge: (kind: string, q: string) => ["knowledge", kind, q] as const,
  knowledgeItem: (id: string) => ["knowledge-item", id] as const,
  evalRuns: ["eval-runs"] as const,
  evalRun: (id: string) => ["eval-run", id] as const,
  chaos: ["chaos"] as const,
  settings: ["settings"] as const,
  integrations: ["integrations"] as const,
  users: ["users"] as const,
};

export function useMe() {
  return useQuery({
    queryKey: keys.me,
    queryFn: async (): Promise<Me | null> => {
      try {
        return await client.request<Me>(`${API}/auth/me`);
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) return null;
        throw err;
      }
    },
    staleTime: 60_000,
  });
}

export const ROLE_RANK = { viewer: 0, approver: 1, admin: 2 } as const;

export function hasRole(me: Me | null | undefined, minimum: keyof typeof ROLE_RANK): boolean {
  return Boolean(me?.role && ROLE_RANK[me.role] >= ROLE_RANK[minimum]);
}

export const useOverview = () =>
  useQuery({
    queryKey: keys.overview,
    queryFn: () => client.request<Overview>(`${API}/stats/overview`),
    refetchInterval: 30_000,
  });

export const useIncidents = (f: IncidentFilters, refetchInterval?: number) =>
  useQuery({
    queryKey: keys.incidents(f),
    queryFn: () => client.request<Page<Incident>>(`${API}/incidents`, { query: { ...f } }),
    placeholderData: keepPreviousData,
    refetchInterval,
  });

export const useIncident = (id: string) =>
  useQuery({
    queryKey: keys.incident(id),
    queryFn: () => client.request<IncidentDetail>(`${API}/incidents/${id}`),
  });

export async function fetchAllSteps(id: string): Promise<StepEvent[]> {
  const out: StepEvent[] = [];
  let after = 0;
  for (let i = 0; i < 50; i++) {
    const page = await client.request<{ items: StepEvent[]; next_after_seq: number }>(
      `${API}/incidents/${id}/steps`,
      {
        query: { after_seq: after, limit: 1000 },
      },
    );
    out.push(...page.items);
    if (page.items.length < 1000) break;
    after = page.next_after_seq;
  }
  return out;
}

export const useSteps = (id: string, enabled: boolean) =>
  useQuery({ queryKey: keys.steps(id), queryFn: () => fetchAllSteps(id), enabled, staleTime: Infinity });

export const useEvidence = (id: string | null) =>
  useQuery({
    queryKey: keys.evidence(id ?? ""),
    queryFn: () => client.request<EvidenceItem>(`${API}/evidence/${id ?? ""}`),
    enabled: Boolean(id),
    staleTime: Infinity,
  });

export const usePostmortem = (id: string) =>
  useQuery({
    queryKey: keys.postmortem(id),
    queryFn: async (): Promise<Postmortem | null> => {
      try {
        return await client.request<Postmortem>(`${API}/incidents/${id}/postmortem`);
      } catch (err) {
        if (err instanceof ApiError && err.status === 404) return null;
        throw err;
      }
    },
  });

export function useSavePostmortem(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (markdown: string) =>
      client.request<Postmortem>(`${API}/incidents/${id}/postmortem`, { method: "PUT", json: { markdown } }),
    onSuccess: (pm) => {
      qc.setQueryData(keys.postmortem(id), pm);
    },
  });
}

export function useReviewPostmortem(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      client.request<{ reviewed: boolean }>(`${API}/incidents/${id}/postmortem/review`, { method: "POST" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.postmortem(id) }),
  });
}

export function useDecide(incidentId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      decision: "approve" | "reject";
      proposal_id: string;
      proposal_hash: string;
      reason?: string;
    }) =>
      client.request<{ approval_id: string }>(`${API}/incidents/${incidentId}/${input.decision}`, {
        json:
          input.decision === "approve"
            ? { proposal_id: input.proposal_id, proposal_hash: input.proposal_hash }
            : { proposal_id: input.proposal_id, proposal_hash: input.proposal_hash, reason: input.reason },
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.incident(incidentId) }),
  });
}

export const useReplays = () =>
  useQuery({ queryKey: keys.replays, queryFn: () => client.request<Page<Incident>>(`${API}/replays`) });

export const useKnowledge = (kind: string, q: string) =>
  useQuery({
    queryKey: keys.knowledge(kind, q),
    queryFn: () => client.request<{ items: KnowledgeItem[] }>(`${API}/knowledge`, { query: { kind, q } }),
    placeholderData: keepPreviousData,
  });

export const useKnowledgeItem = (id: string | null) =>
  useQuery({
    queryKey: keys.knowledgeItem(id ?? ""),
    queryFn: () => client.request<KnowledgeItem>(`${API}/knowledge/${id ?? ""}`),
    enabled: Boolean(id),
  });

export const useEvalRuns = () =>
  useQuery({
    queryKey: keys.evalRuns,
    queryFn: () => client.request<{ items: EvalRun[] }>(`${API}/eval/runs`),
  });

export const useEvalRun = (id: string | null) =>
  useQuery({
    queryKey: keys.evalRun(id ?? ""),
    queryFn: () => client.request<EvalRunDetail>(`${API}/eval/runs/${id ?? ""}`),
    enabled: Boolean(id),
  });

export const useChaosStatus = (enabled: boolean) =>
  useQuery({
    queryKey: keys.chaos,
    queryFn: () => client.request<ChaosStatus>(`${API}/chaos/status`),
    enabled,
    refetchInterval: 5_000,
  });

export const useSettings = (enabled: boolean) =>
  useQuery({
    queryKey: keys.settings,
    queryFn: () => client.request<TriageSettings>(`${API}/settings`),
    enabled,
  });

export const useIntegrations = (enabled: boolean) =>
  useQuery({
    queryKey: keys.integrations,
    queryFn: () => client.request<Integrations>(`${API}/settings/integrations`),
    enabled,
  });

export const useUsers = (enabled: boolean) =>
  useQuery({
    queryKey: keys.users,
    queryFn: () => client.request<{ items: TriageUser[] }>(`${API}/settings/users`),
    enabled,
  });
