# Enterprise R&D Engineering & GenAI Architecture

This document specifies the enterprise architecture for the upgraded ShopDeck platform, detailing document ingestion, hybrid retrieval, grounded RAG, asynchronous processing, security, and deterministic evaluation.

---

## 1. High-Level Architecture Diagram

```mermaid
flowchart TD
    subgraph ClientLayer ["Client & Ingestion Layer"]
        UI["Web UI / RAG Drawer"]
        API["FastAPI REST Endpoints (/ask, /documents, /auth)"]
    end

    subgraph SecurityLayer ["Security & RBAC Layer"]
        AUTH["JWT / Bearer Token & Role Auth"]
        AUDIT["Audit Logging Engine (Sanitized, Zero Leakage)"]
    end

    subgraph IngestionPipeline ["Document Ingestion Pipeline"]
        CONN_REG["Pluggable Connector Registry"]
        TXT_CONN["TXT / Markdown Connector"]
        PDF_CONN["PDF Multi-Page Connector (pypdf)"]
        CHUNKER["Recursive Semantic Chunker (Context Overlap)"]
        EMBED_MOD["Modular Embedding Factory (Hash / OpenAI / SentenceTransformers)"]
    end

    subgraph AsyncWorkerLayer ["Asynchronous Execution"]
        BG_TASKS["FastAPI BackgroundTasks / Workers"]
        JOB_TRACK["Job Status & Progress Tracker (0-100%)"]
    end

    subgraph StorageLayer ["PostgreSQL + pgvector (Unified Operational Store)"]
        DOCS_TABLE["documents (Metadata, RBAC Roles, Status)"]
        CHUNKS_TABLE["document_chunks (pgvector 256/1536 dim, text, page)"]
        USERS_TABLE["users & roles"]
        AUDIT_TABLE["audit_logs (Sanitized events)"]
        JOBS_TABLE["jobs (Async progress)"]
    end

    subgraph RetrievalEngine ["Hybrid Search Engine"]
        FTS["PostgreSQL Full-Text Search (ts_rank_cd / plainto_tsquery)"]
        VEC_SEARCH["pgvector Cosine Distance (<=>)"]
        RBAC_PUSH["RBAC Permission Filter Pushdown (SQL Level)"]
        RRF["Reciprocal Rank Fusion (RRF k=60) + Convex Ranking"]
    end

    subgraph RAGCore ["Grounded RAG & LLM Reliability"]
        RETRIEVAL["Retrieved Evidence Context Snippets"]
        RESILIENT["Resilient LLM Client (Retries, Exp Backoff)"]
        PRIMARY_LLM["Primary LLM (OpenAI / Local)"]
        FALLBACK_LLM["Fallback Grounded Provider"]
        GUARDRAILS["Anti-Hallucination Citation Filter"]
        STRICT_OUTPUT["Pydantic Schema Validation (RAGResponse)"]
    end

    UI --> API
    API --> AUTH
    AUTH --> AUDIT
    API --> IngestionPipeline
    IngestionPipeline --> BG_TASKS
    BG_TASKS --> JOB_TRACK
    BG_TASKS --> StorageLayer
    
    API --> RetrievalEngine
    RetrievalEngine --> StorageLayer
    RetrievalEngine --> RBAC_PUSH
    RBAC_PUSH --> RRF
    RRF --> RETRIEVAL
    RETRIEVAL --> RESILIENT
    RESILIENT --> PRIMARY_LLM
    PRIMARY_LLM -. Failure .-> FALLBACK_LLM
    RESILIENT --> GUARDRAILS
    GUARDRAILS --> STRICT_OUTPUT
    STRICT_OUTPUT --> UI
```

---

## 2. Ingestion → Indexing → Retrieval → RAG Flow

1. **Ingestion**:
   - Clients invoke `POST /documents/upload` or `POST /documents/ingest-text`.
   - The `ConnectorRegistry` resolves the appropriate connector (`TxtDocumentConnector`, `PdfDocumentConnector`).
   - Text is extracted along with structural metadata (page count, author, creation timestamp).

2. **Chunking**:
   - `TextChunker` splits continuous documents into bounded chunks (default `chunk_size=500`, `chunk_overlap=80`).
   - Sentence and paragraph boundaries are respected; character offsets (`char_start`, `char_end`) and `page_number` are tagged per chunk.

3. **Indexing**:
   - The modular `BaseEmbeddingProvider` computes vector embeddings.
   - Text chunks and vectors are stored in PostgreSQL using native `pgvector.sqlalchemy.Vector`.
   - Document metadata and RBAC permission arrays (`allowed_roles`) are stored in `documents`.

4. **Retrieval (Hybrid Search)**:
   - Queries invoke `search_documents_hybrid()`.
   - **Lexical Layer**: PostgreSQL full-text search (`to_tsvector` + `plainto_tsquery` + `ts_rank_cd`) matches keyword variants, handles exact names, and ranks frequency.
   - **Vector Layer**: `pgvector` calculates cosine distance (`c.embedding <=> CAST(:vec AS vector)`).
   - **RBAC Pushdown**: SQL query enforces:
     `WHERE (d.user_id = :user_id OR :user_role = ANY(d.allowed_roles) OR '*' = ANY(d.allowed_roles) OR :user_role = 'admin')`
     Unauthorized document chunks are filtered out before reaching application memory or LLMs.
   - **Reciprocal Rank Fusion (RRF)**: Combines rankings:
     $$\text{RRF}(d) = \sum_{m \in \{\text{lexical}, \text{vector}\}} \frac{w_m}{k + \text{rank}_m(d)}$$
     where $k=60$, ensuring balanced lexical precision and semantic generalization.

5. **Grounded RAG Synthesis**:
   - User submits question to `POST /ask`.
   - Top $K$ context chunks are formatted as strictly numbered evidence snippets `[Source 1: Title (p.X)]`.
   - System prompts constrain the LLM to answer using only supplied context.
   - `ResilientLLMClient` executes requests with exponential backoff retries and fallback switching.
   - Post-processor verifies citations against retrieved source indices, stripping invented or hallucinated citations.

---

## 3. Why PostgreSQL + pgvector?

| Consideration | Dedicated Vector DB (e.g. Pinecone/Milvus) | PostgreSQL + pgvector (ShopDeck) |
|---|---|---|
| **Operational Simplicity** | Requires operating, securing, and monitoring 2 distinct database clusters. | Single mature operational database engine. |
| **Data Consistency & ACID** | Distributed synchronization lag; document updates require dual-write reconciliation. | True ACID transactions: document, chunks, embeddings, and audit trails commit atomically. |
| **RBAC / Metadata Filtering** | Limited post-filtering or complex pre-filtering sync; index fragmentation. | Native SQL joins and index pushdown (`JOIN documents d ON d.id = c.document_id WHERE allowed_roles`). |
| **Hybrid Search** | Requires external orchestration between search engine and vector DB. | Built-in lexical full-text search and vector distance in one unified SQL engine. |
| **Cost & Footprint** | Additional cloud managed service fees or container resources. | Runs within standard PostgreSQL container or managed AWS RDS / GCP Cloud SQL. |

---

## 4. Why Asynchronous Processing?

- **Non-blocking Event Loop**: Parsing large PDFs (tens to hundreds of pages) and generating vector embeddings takes significant CPU/network time. Blocking synchronous HTTP handlers would degrade API throughput.
- **Client Polling**: Ingestion endpoints return `202 Accepted` with a `job_id`. Clients poll `GET /jobs/{id}` displaying real-time progress (`0% → 40% → 80% → 100%`).
- **Resiliency & Retries**: Background jobs isolate parser crashes (e.g. corrupted PDF streams) without dropping client connections, logging actionable error descriptions on the job record.

---

## 5. Security & Compliance Model

- **Authentication**: JWT access tokens (HMAC SHA-256) issued via `POST /auth/register` and `POST /auth/login`. Password credentials hashed using `bcrypt` with unique salts.
- **Role-Based Access Control (RBAC)**: Support for roles (`admin`, `researcher`, `user`). Document access is governed by `allowed_roles` arrays or owner identity.
- **Filter Pushdown**: Retrieval permissions are enforced directly in the database query. Unauthorized documents never enter the RAG prompt context.
- **Audit Logging**: Every sensitive action (`INGEST`, `SEARCH`, `RAG_QUERY`, `USER_LOGIN`) writes to `audit_logs`.
  - Sensitive credentials (`password`, `token`, `api_key`) and proprietary raw document content are automatically sanitized and redacted before persistence.

---

## 6. Evaluation Methodology & Deterministic Benchmark

To prevent GenAI regressions, the repository incorporates an automated benchmark suite (`app/evaluation/`):

- **Dataset**: `dataset.json` contains curated enterprise test documents and domain queries with ground-truth target documents and expected key factual terms.
- **Metrics Measured**:
  - **Retrieval Recall@K**: Fraction of queries where the expected document is retrieved in the top $K$ chunks.
  - **Retrieval Precision@K**: Density of relevant document chunks among all retrieved chunks.
  - **Mean Reciprocal Rank (MRR)**: Evaluates ranking quality ($\frac{1}{\text{rank}}$ of first correct chunk).
  - **Answer Grounding / Fact Coverage**: Coverage of mandatory factual concepts present in the generated answer.
  - **Citation Attribution**: Verification that citations point to valid sources without hallucination.
  - **Latency (p50, p95)**: End-to-end response time in milliseconds.
  - **Failure Rate**: Percentage of queries failing due to upstream provider or database errors.
- **CI / Regression Integration**: Automated test `tests/test_evaluation_pipeline.py` executes on every build, asserting zero failure rate and minimum threshold targets.

---

## 7. Current Limitations & Future Roadmap

1. **OCR Support**: Current PDF connector extracts embedded text via `pypdf`. Scanned image-only PDFs require an upstream OCR engine (e.g., Tesseract or Google Cloud Vision).
2. **Distributed Celery / Redis Workers**: For high-scale multi-node cluster deployments, the background task runner can transition from process-local workers to a distributed Celery worker pool using Redis as broker.
3. **Multi-Model Reranker**: While RRF combines keyword and vector ranks effectively, a cross-encoder reranker (e.g. Cohere or BGE Reranker) can be added as an optional re-ranking pass over top 50 candidates.
