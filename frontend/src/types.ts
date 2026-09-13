export type StoreStatus = "pending" | "connecting" | "scanning" | "parsing" | "normalizing" | "indexing" | "ready" | "degraded" | "failed";
export type SourceKind = "shopping" | "developer";

export interface Store {
  id: string;
  name: string;
  url: string;
  domain: string;
  logo_url: string | null;
  banner_url: string | null;
  accent_color: string | null;
  status: StoreStatus;
  kind: SourceKind;
  status_detail: string | null;
  product_count: number;
  created_at: string;
  last_refresh_succeeded_at: string | null;
}

export interface Variant {
  id: string;
  label: string;
  size: string | null;
  color: string | null;
  price: number | null;
  availability: "in_stock" | "out_of_stock" | "unknown";
}

export interface Product {
  id: string;
  store_id: string;
  name: string;
  description: string | null;
  brand: string | null;
  price: number | null;
  currency: string | null;
  images: string[];
  original_url: string;
  availability: "in_stock" | "out_of_stock" | "unknown";
  tags: string[];
  variants: Variant[];
  is_saved: boolean;
  raw_attributes: Record<string, unknown> | null;
}

/** Type guard + narrow accessor for the repo-specific fields GitHubConnector
 * populates in raw_attributes — keeps the "is this a repo" check and field
 * access in one place instead of scattered optional-chaining. */
export interface RepoAttributes {
  kind: "repo";
  stars: number;
  forks: number;
  open_issues: number;
  language: string | null;
  is_fork: boolean;
  archived: boolean;
  pushed_at: string | null;
}

export function asRepoAttributes(raw: Record<string, unknown> | null): RepoAttributes | null {
  if (raw && raw.kind === "repo") return raw as unknown as RepoAttributes;
  return null;
}

export interface SearchResultItem {
  product: Product;
  score: number;
  store_name: string;
}

export interface SearchResponse {
  query: string;
  total_results: number;
  stores_searched: number;
  results: SearchResultItem[];
}

export interface SavedProductEntry {
  id: string;
  created_at: string;
  product: Product;
}

export interface Alert {
  id: string;
  product_id: string;
  email: string;
  enabled: boolean;
  triggered_at: string | null;
  created_at: string;
}

export interface ApiError {
  detail: string;
}
