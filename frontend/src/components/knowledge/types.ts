// Shapes returned by the RAG endpoints (/ask, /products/ask, /discover/search/{id}/ask).

export type SourceKind = "upload" | "catalogue_product" | "discovery_listing";
export type AskScope = "all" | "documents" | "deck" | "research";

export interface EvidenceSnippet {
  source_index: number;
  chunk_id: string;
  document_id: string;
  document_title: string;
  page_number: number | null;
  chunk_index: number;
  content: string;
  relevance_score: number;
  source_kind: SourceKind;
  source_uri: string | null;
  section: string | null;
  product_id: string | null;
  listing_id: string | null;
}

export interface Citation {
  source_index: number;
  document_title: string;
  page_number: number | null;
  claim: string | null;
  source_kind: SourceKind;
  source_uri: string | null;
  product_id: string | null;
  listing_id: string | null;
}

export interface RAGResponse {
  question: string;
  answer: string;
  evidence: EvidenceSnippet[];
  citations: Citation[];
  grounded: boolean;
  confidence_score: number;
  model_used: string;
  latency_ms: number;
  warning?: string | null;
}

export const SECTION_LABELS: Record<string, string> = {
  overview: "Overview",
  specifications: "Specifications",
  attributes: "Details",
  variants: "Variants",
  description: "Description",
  reviews: "Reviews",
  review_themes: "Review themes",
};

export const KIND_LABELS: Record<SourceKind, string> = {
  upload: "Document",
  catalogue_product: "Deck product",
  discovery_listing: "Retailer listing",
};
