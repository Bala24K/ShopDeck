import type { Store, Product, SearchResponse, SavedProductEntry, Alert } from "../types";

const BASE_URL = import.meta.env.VITE_API_BASE_URL || "http://127.0.0.1:8000";

export class ApiRequestError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${BASE_URL}${path}`, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
  } catch {
    throw new ApiRequestError("Can't reach the ShopDeck server. Is the backend running?", 0);
  }

  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try {
      const body = await res.json();
      if (body?.detail) detail = body.detail;
    } catch {
      // response wasn't JSON — keep the generic message
    }
    throw new ApiRequestError(detail, res.status);
  }

  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

export const api = {
  health: () => request<{ status: string; database: boolean }>("/health"),

  listStores: () => request<Store[]>("/stores"),
  addStore: (url: string) => request<Store>("/stores", { method: "POST", body: JSON.stringify({ url }) }),
  removeStore: (id: string) => request<void>(`/stores/${id}`, { method: "DELETE" }),
  refreshStore: (id: string) => request<{ result: string; error_message: string | null }>(`/stores/${id}/refresh`, { method: "POST" }),

  search: (query: string, opts?: { minPrice?: number; maxPrice?: number }) => {
    const params = new URLSearchParams({ q: query });
    if (opts?.minPrice != null) params.set("min_price", String(opts.minPrice));
    if (opts?.maxPrice != null) params.set("max_price", String(opts.maxPrice));
    return request<SearchResponse>(`/search?${params.toString()}`);
  },

  getProduct: (id: string) => request<Product>(`/products/${id}`),

  listSaved: () => request<SavedProductEntry[]>("/saved-products"),
  saveProduct: (productId: string) => request<SavedProductEntry>("/saved-products", { method: "POST", body: JSON.stringify({ product_id: productId }) }),
  unsaveProduct: (productId: string) => request<void>(`/saved-products/${productId}`, { method: "DELETE" }),

  listAlerts: () => request<Alert[]>("/alerts"),
  createAlert: (productId: string, email: string) => request<Alert>("/alerts", { method: "POST", body: JSON.stringify({ product_id: productId, email }) }),
  deleteAlert: (id: string) => request<void>(`/alerts/${id}`, { method: "DELETE" }),

  // Enterprise GenAI & Document RAG
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  askRAG: (question: string, topK = 5) => request<any>("/ask", {
    method: "POST",
    body: JSON.stringify({ question, top_k: topK }),
  }),
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  ingestText: (title: string, content: string, filename = "document.txt", sync = true) => request<any>("/documents/ingest-text", {
    method: "POST",
    body: JSON.stringify({ title, content, filename, sync }),
  }),
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  searchDocuments: (query: string) => request<any>(`/search/documents?query=${encodeURIComponent(query)}`),
};
