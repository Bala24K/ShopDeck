import { BASE_URL, qs, request, withAccessToken } from "../../api/client";
import type { CategorySchema, ResearchSessionInfo, ResultsPage, SortKey, StructuredQuery } from "./types";
import type { RAGResponse } from "../knowledge/types";

export interface RetailerInfo {
  key: string;
  name: string;
  connector: string;
  status: string;
  status_detail: string | null;
  categories: string[];
  capabilities: Record<string, unknown> | null;
}

export const discoverApi = {
  interpret: (query: string, category?: string | null) =>
    request<{ query: StructuredQuery; category: CategorySchema | null }>("/discover/interpret", {
      method: "POST", body: JSON.stringify({ query, category: category ?? null }),
    }),
  category: (key: string) => request<CategorySchema>(`/discover/categories/${encodeURIComponent(key)}`),
  retailers: () => request<{ retailers: RetailerInfo[] }>("/discover/retailers"),
  search: (body: { query?: string; structured?: StructuredQuery; session_id?: string | null; retailers?: string[] | null }) =>
    request<{ session_id: string; query: StructuredQuery; category: CategorySchema | null }>("/discover/search", {
      method: "POST", body: JSON.stringify(body),
    }),
  results: (sessionId: string, sort: SortKey, matchesOnly: boolean) =>
    request<ResultsPage>(`/discover/search/${sessionId}${qs({ sort, matches_only: matchesOnly || undefined, limit: 100 })}`),
  cancel: (sessionId: string) => request<{ cancelled: boolean }>(`/discover/search/${sessionId}/cancel`, { method: "POST" }),
  sessions: () => request<{ sessions: ResearchSessionInfo[] }>("/discover/sessions"),
  shortlist: () => request<{ items: { id: string; listing: { id: string; title: string; url: string; price: number | null; currency: string | null; retailer: { name: string } | null } }[] }>("/discover/shortlist"),
  addToShortlist: (listingId: string, sessionId?: string | null) =>
    request<{ id: string }>("/discover/shortlist", { method: "POST", body: JSON.stringify({ listing_id: listingId, session_id: sessionId ?? null }) }),
  // Grounded answer over the documents generated from this session's listings
  ask: (sessionId: string, question: string, listingIds?: string[]) =>
    request<RAGResponse>(`/discover/search/${sessionId}/ask`, {
      method: "POST", body: JSON.stringify({ question, listing_ids: listingIds?.length ? listingIds : null }),
    }),
  removeFromShortlist: (listingId: string) => request<void>(`/discover/shortlist/${listingId}`, { method: "DELETE" }),
};

export const searchEventsUrl = (sessionId: string) => withAccessToken(`${BASE_URL}/discover/search/${sessionId}/events`);
