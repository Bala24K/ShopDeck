"""
Product knowledge: turns the product data ShopDeck collects into RAG
documents, so grounded answers can be given about real products.

    deck catalogue (stores -> products)      ─┐
                                              ├─> builder ─> sections ─> chunks ─> embeddings ─> documents / document_chunks
    research (retailers -> listings, reviews) ─┘                                                        │
                                                                     RAG (/ask, /products/ask, /discover/sessions/{id}/ask)

* builder.py: one structured document per product or listing, in sections
  (overview, specifications, variants, description, reviews, review themes).
  Only data that was actually collected is written; missing fields are left
  out, never filled in, and unverified attributes say so in the text.
* sync.py: idempotent upsert keyed by the source row, skipped when the
  content hash is unchanged; deletes documents for delisted products.
  Runs as durable jobs after store refreshes and discovery searches, and
  on demand before a scoped question so answers never use stale data.
"""
