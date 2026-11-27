import type {
  Store, Product, SearchResponse, SavedProductEntry, Alert,
  Job, JobPage, QueueStatus, RefreshRun, CataloguePage, CatalogueQuery,
} from "../types";
import type { AskScope, RAGResponse } from "../components/knowledge/types";
import { getToken, handleUnauthorized } from "../auth/session";

export const BASE_URL = import.meta.env.VITE_API_BASE_URL || "http://127.0.0.1:8000";

export class ApiRequestError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const headers = new Headers(options?.headers);
  if (!headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  const token = getToken();
  if (token && !headers.has("Authorization")) headers.set("Authorization", `Bearer ${token}`);
  let res: Response;
  try {
    res = await fetch(`${BASE_URL}${path}`, { ...options, headers });
  } catch {
    throw new ApiRequestError("Can't reach the ShopDeck server. Is the backend running?", 0);
  }

  if (res.status === 401 && !path.startsWith("/auth/login") && !path.startsWith("/auth/register")) {
    handleUnauthorized();   // expired or missing token: the auth gate shows the sign-in screen
  }

  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const body = await res.json();
      if (body?.detail) detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      // response wasn't JSON — keep the generic message
    }
    throw new ApiRequestError(detail, res.status);
  }

  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

export function qs(params: Record<string, string | number | boolean | undefined | null>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") search.set(key, String(value));
  }
  const s = search.toString();
  return s ? `?${s}` : "";
}

/** Adds the access token to an EventSource URL (EventSource can't send headers). */
export function withAccessToken(url: string): string {
  const token = getToken();
  if (!token) return url;
  return `${url}${url.includes("?") ? "&" : "?"}access_token=${encodeURIComponent(token)}`;
}

export interface AuthUser {
  id: string;
  email: string;
  role: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  user_id: string;
  email: string;
  role: string;
}

export interface RefreshAccepted {
  job_id: string;
  job_status: string;
  deduplicated: boolean;
}

export const api = {
  health: () => request<{ status: string; database: boolean }>("/health"),

  // Authentication
  authConfig: () => request<{ auth_required: boolean }>("/auth/config"),
  me: () => request<AuthUser>("/auth/me"),
  login: (email: string, password: string) =>
    request<TokenResponse>("/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }),
  register: (email: string, password: string) =>
    request<TokenResponse>("/auth/register", { method: "POST", body: JSON.stringify({ email, password }) }),

  listStores: () => request<Store[]>("/stores"),
  addStore: (url: string) => request<Store>("/stores", { method: "POST", body: JSON.stringify({ url }) }),
  removeStore: (id: string) => request<void>(`/stores/${id}`, { method: "DELETE" }),
  refreshStore: (id: string) => request<RefreshAccepted>(`/stores/${id}/refresh`, { method: "POST" }),
  listRefreshes: (storeId: string, limit = 50) => request<RefreshRun[]>(`/stores/${storeId}/refreshes${qs({ limit })}`),

  search: (query: string, opts?: { minPrice?: number; maxPrice?: number }) =>
    request<SearchResponse>(`/search${qs({ q: query, min_price: opts?.minPrice, max_price: opts?.maxPrice })}`),

  catalogue: (query: CatalogueQuery, cursor?: string | null, limit = 200) =>
    request<CataloguePage>(`/products${qs({
      q: query.q, store_id: query.storeId, availability: query.availability,
      min_price: query.minPrice, max_price: query.maxPrice, sort: query.sort, order: query.order,
      limit, cursor: cursor ?? undefined, include_total: cursor ? undefined : true,
    })}`),

  getProduct: (id: string) => request<Product>(`/products/${id}`),

  listSaved: () => request<SavedProductEntry[]>("/saved-products"),
  saveProduct: (productId: string) => request<SavedProductEntry>("/saved-products", { method: "POST", body: JSON.stringify({ product_id: productId }) }),
  unsaveProduct: (productId: string) => request<void>(`/saved-products/${productId}`, { method: "DELETE" }),

  listAlerts: () => request<Alert[]>("/alerts"),
  createAlert: (productId: string, email: string) => request<Alert>("/alerts", { method: "POST", body: JSON.stringify({ product_id: productId, email }) }),
  deleteAlert: (id: string) => request<void>(`/alerts/${id}`, { method: "DELETE" }),

  // Job queue / operations
  listJobs: (filters: { status?: string; jobType?: string }, cursor?: string | null, limit = 50) =>
    request<JobPage>(`/jobs${qs({ status: filters.status, job_type: filters.jobType, cursor: cursor ?? undefined, limit })}`),
  getJob: (id: string) => request<Job>(`/jobs/${id}`),
  retryJob: (id: string) => request<Job>(`/jobs/${id}/retry`, { method: "POST" }),
  queueStatus: () => request<QueueStatus>("/jobs/queue/status"),

  // Enterprise GenAI & Document RAG
  askRAG: (question: string, topK = 5, scope: AskScope = "all") => request<RAGResponse>("/ask", {
    method: "POST",
    body: JSON.stringify({ question, top_k: topK, scope }),
  }),
  // Grounded answers about deck products (documents generated from the catalogue)
  askProducts: (question: string, productIds?: string[]) => request<RAGResponse>("/products/ask", {
    method: "POST",
    body: JSON.stringify({ question, product_ids: productIds?.length ? productIds : null }),
  }),
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  ingestText: (title: string, content: string, filename = "document.txt", sync = true) => request<any>("/documents/ingest-text", {
    method: "POST",
    body: JSON.stringify({ title, content, filename, sync }),
  }),
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  searchDocuments: (query: string) => request<any>(`/search/documents?query=${encodeURIComponent(query)}`),
};

export const eventStreamUrl = (lastEventId?: string | null) =>
  withAccessToken(`${BASE_URL}/events/stream${qs({ lastEventId: lastEventId ?? undefined })}`);
