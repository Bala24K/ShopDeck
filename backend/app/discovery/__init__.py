"""
Query-driven product discovery across retailers.

Layers (each its own module, each testable without the others):

  categories/  category taxonomy + attribute schemas (code-defined, versioned)
  units        unit/currency normalisation shared by query parsing and extraction
  attributes   validation of one observed value against a category schema
  query/       natural-language request -> StructuredQuery
  connectors/  RetailerConnector contract and implementations
  extraction/  listing -> attribute observations with provenance
  matching     conservative entity resolution
  ranking      per-category ranking profiles with explanations
  reviews      review ingestion and evidence-backed themes
  service      orchestration (search fan-out, cache, persistence)

This package is separate from the deck (app/parsers, app/services/store_service):
deck stores are per-user whole-catalogue pulls; discovery listings are global
and found by query. Shared mechanics (HTTP client, SSRF guard, job queue,
embeddings) are imported, not copied.
"""
