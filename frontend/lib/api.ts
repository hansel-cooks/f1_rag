// Typed client for POST /api/v1/ask. Shapes mirror backend/app/schemas/api.py.

export const API_BASE = (process.env.NEXT_PUBLIC_API_BASE ?? "http://localhost:8000").replace(/\/$/, "");

export type AskMode = "answer" | "evidence_only" | "insufficient_evidence";

export interface Citation {
  id: string;
  document_id: number;
  url: string;
  page: number | null;
  pages: number[];
  section: string | null;
  kind: string;
  source: string;
  excerpt: string;
  span_ids: number[];
  article_id: number | null;
  article_path: string | null;
  issue: string | null;
  issue_published_at: string | null;
  effective_date_status: string | null;
  same_text_issues: string[];
  incident_id: number | null;
  decision_id: number | null;
  event_name: string | null;
  is_synthetic: boolean;
}

export interface Claim {
  text: string;
  citations: string[];
}

export interface AskResponse {
  mode: AskMode;
  answer: { claims: Claim[]; missing_information: string } | null;
  citations: Citation[];
  coverage: {
    index_version: string;
    evidence_considered: number;
    season: number | null;
    event: string | null;
    driver: string | null;
    article_references: string[];
    as_of: string | null;
    synthetic_included: boolean;
    /** The server read the question as a follow-up to the earlier ones. */
    follow_up?: boolean;
  };
  warnings: string[];
  notice: string;
  model: { provider: string; model: string; attempts: number } | null;
  latency_ms: number;
  trace_id: string | null;
}

export interface AskParams {
  question: string;
  season?: number;
  asOf?: string;
  /** Question vector computed in the browser (see lib/useEmbedder.ts). */
  queryEmbedding?: { model: string; vector: number[] };
  /** Earlier questions of this chat, oldest first (at most 4). Answers are never sent. */
  history?: string[];
  /** Vector of the last earlier question and this one, joined by a newline. */
  contextEmbedding?: { model: string; vector: number[] };
  /** The user's own provider key: sent with this request only, never stored. */
  llm?: LlmCredential;
}

export interface LlmCredential {
  provider: string;
  model: string;
  apiKey: string;
}

export interface ProviderInfo {
  id: string;
  label: string;
  host: string;
  default_model: string | null;
  data_note: string;
}

export interface ProvidersResponse {
  byok: "off" | "optional" | "required";
  providers: ProviderInfo[];
  notice: string;
}

export interface ModelInfo {
  id: string;
  label: string;
  free: boolean | null;
}

export class ApiError extends Error {
  constructor(
    public code: string,
    message: string,
    public status: number,
    public traceId: string | null,
    public retryAfter: number | null,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, init);
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") throw e;
    throw new ApiError("network_error", `Could not reach the API at ${API_BASE}.`, 0, null, null);
  }
  if (!res.ok) {
    let code = "http_error";
    let message = `The API returned HTTP ${res.status}.`;
    let traceId: string | null = res.headers.get("x-request-id");
    try {
      const err = await res.json();
      code = err.code ?? code;
      message = err.message ?? message;
      traceId = err.trace_id ?? traceId;
    } catch {
      /* non-JSON error body */
    }
    const ra = Number(res.headers.get("retry-after"));
    throw new ApiError(code, message, res.status, traceId, Number.isFinite(ra) && ra > 0 ? ra : null);
  }
  return (await res.json()) as T;
}

export function getProviders(signal?: AbortSignal): Promise<ProvidersResponse> {
  return request<ProvidersResponse>("/api/v1/llm/providers", { signal });
}

/** Checks the key with the provider (its model list costs no tokens). The key is not stored. */
export function listModels(provider: string, apiKey: string, signal?: AbortSignal) {
  return request<{ provider: ProviderInfo; models: ModelInfo[] }>("/api/v1/llm/models", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ provider, api_key: apiKey }),
    signal,
  });
}

export async function ask(params: AskParams, signal?: AbortSignal): Promise<AskResponse> {
  const body: Record<string, unknown> = { question: params.question };
  if (params.asOf) body.as_of = params.asOf;
  if (params.season) body.filters = { season: params.season };
  if (params.queryEmbedding) body.query_embedding = params.queryEmbedding;
  if (params.history?.length) body.history = params.history;
  if (params.contextEmbedding) body.context_embedding = params.contextEmbedding;
  if (params.llm) body.llm = { provider: params.llm.provider, model: params.llm.model, api_key: params.llm.apiKey };
  return request<AskResponse>("/api/v1/ask", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
}

export interface SimilarIncident {
  id: number;
  season: number;
  event_name: string;
  session: string | null;
  category: string;
  fact_summary: string;
  drivers: string[];
  outcome: string | null;
  is_synthetic: boolean;
  source: { url: string; title: string; document_no: string | null };
  score: number;
  fact_similarity: number;
  same_category: boolean;
  same_event: boolean;
  shared_articles: string[];
  penalties: string[];
}

export interface SimilarIncidents {
  incident_id: number;
  method: string;
  items: SimilarIncident[];
}

/** Precedents: incidents whose facts are most like this one's, with their outcomes. */
export function getSimilar(incidentId: number, k = 5, signal?: AbortSignal): Promise<SimilarIncidents> {
  return request<SimilarIncidents>(`/api/v1/incidents/${incidentId}/similar?k=${k}`, { signal });
}

export const CATEGORY_LABEL: Record<string, string> = {
  collision: "Collision",
  forcing_off_track: "Forcing off track",
  leaving_track_advantage: "Left track, advantage",
  unsafe_rejoin: "Unsafe rejoin",
  impeding: "Impeding",
};

export const OUTCOME_LABEL: Record<string, string> = {
  penalty: "Penalty",
  no_further_action: "No further action",
  warning: "Warning",
};

export const KIND_LABEL: Record<string, string> = {
  article: "Regulation",
  decision_fact: "Decision: facts",
  decision_outcome: "Decision: outcome",
  decision_reason: "Decision: reasons",
};
