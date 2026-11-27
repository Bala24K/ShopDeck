// Discovery API shapes (backend: app/api/discover.py, app/discovery/*).

export type ConstraintOp = "eq" | "in" | "gte" | "lte" | "between" | "contains" | "composition_min" | "is_true" | "is_false";

export interface Constraint {
  attribute: string;
  op: ConstraintOp;
  value: unknown;
  unit: string | null;
  hard: boolean;
  weight: number;
  source: "query" | "use_case" | "llm" | "user";
  text: string | null;
  needs_confirmation: boolean;
}

export interface Budget {
  min: string | null;
  max: string | null;
  currency: string;
  hard: boolean;
  text: string | null;
  currency_assumed: boolean;
}

export interface StructuredQuery {
  original: string;
  category: string | null;
  category_confidence: number;
  category_alternatives: string[];
  schema_version: number | null;
  constraints: Constraint[];
  budget: Budget | null;
  qualities: { key: string; text: string }[];
  use_cases: string[];
  region: string | null;
  merchants: string[];
  keywords: string;
  ambiguities: { text: string; reason: string; candidates: string[] }[];
  unparsed: string[];
  interpreter: string;
}

export interface AttributeSchema {
  key: string;
  label: string;
  type: "number" | "enum" | "multi_enum" | "boolean" | "text" | "composition";
  dimension: string | null;
  values: string[];
  hard_filterable: boolean;
  ranking: boolean;
  role: "identity" | "variant" | "descriptive";
  higher_is_better: boolean | null;
  min: number | null;
  max: number | null;
}

export interface CategorySchema {
  key: string;
  label: string;
  version: number;
  parent: string | null;
  comparison: string[];
  attributes: AttributeSchema[];
  qualities: { key: string; phrases: string[] }[];
  use_cases: { key: string; phrases: string[] }[];
}

export interface RetailerProgress {
  key: string;
  name?: string | null;
  status: string;            // searching | ok | empty | failed | timeout | cancelled | awaiting_credentials | blocked_by_policy | disabled
  detail?: string | null;
  results?: number | null;
  cache?: string | null;     // live | fresh | stale | mixed
}

export interface AttributeValue {
  v: unknown;
  u?: string | null;
  verified: boolean;
  m?: string;
  src?: string;
  conflict?: string[];
  variants?: boolean;
}

export interface QualityEvidence {
  score: number | null;
  positive: number;
  negative: number;
  sample: number;
  themes: Record<string, { positive: number; negative: number; quotes: { text: string; polarity: string; url: string | null; date: string | null }[] }>;
}

export interface Ranking {
  status: "match" | "partial";
  score: number;
  components: Record<string, number | null>;
  constraints: { attribute: string; op: string; value: unknown; hard: boolean; outcome: "pass" | "fail" | "unverified" | "unknown"; observed: unknown; detail: string }[];
  budget: string | null;
  missing: string[];
  explanation: { factor: string; value: number | null; weight?: number; contribution?: number | null; detail?: string }[];
  drawbacks: string[];
  evidence: Record<string, QualityEvidence>;
}

export interface ResearchResult {
  id: string;
  title: string;
  brand: string | null;
  url: string;
  images: string[];
  retailer: { key: string; name: string } | null;
  seller: string | null;
  price: number | null;
  price_max: number | null;
  currency: string | null;
  availability: string;
  category: string | null;
  attributes: Record<string, AttributeValue>;
  canonical_product_id: string | null;
  last_checked_at: string | null;
  first_seen_at: string | null;
  gone: boolean;
  extraction: string;
  ranking: Ranking;
}

export interface ResearchSessionInfo {
  id: string;
  original_query: string;
  category: string | null;
  status: "open" | "running" | "done" | "failed";
  summary: { retailers?: RetailerProgress[]; results?: number; elapsed_ms?: number; first_result_ms?: number | null };
  versions: number;
  created_at: string;
  updated_at: string;
}

export interface ResultsPage {
  session: ResearchSessionInfo;
  query: StructuredQuery;
  comparison_attributes: string[];
  total: number;
  counts: { match: number; partial: number; excluded: number };
  excluded_reasons: Record<string, number>;
  results: ResearchResult[];
  same_product_groups: Record<string, string[]>;
  sort: string;
}

export type SortKey = "best" | "price_asc" | "price_desc" | "spec_match" | "newest" | "availability";
