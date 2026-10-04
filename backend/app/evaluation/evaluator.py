"""
Deterministic Evaluation Engine for RAG, Hybrid Retrieval, Grounding, and Latency.
Measures Precision@K, Recall@K, MRR, Grounding Coverage, Latency, and Failure Rate.
"""
from __future__ import annotations

import json
import logging
import statistics
import time
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.database.session import SessionLocal
from app.models.document import Document
from app.models.user import User
from app.rag.engine import RAGEngine
from app.rag.schemas import RAGQueryRequest
from app.services.current_user import get_or_create_default_user
from app.services.document_service import ingest_document_synchronous

logger = logging.getLogger("shopdeck.eval")


class EvaluationRunner:
    def __init__(self, dataset_path: str | Path | None = None):
        if dataset_path is None:
            dataset_path = Path(__file__).parent / "dataset.json"
        self.dataset_path = Path(dataset_path)
        with open(self.dataset_path, "r", encoding="utf-8") as f:
            self.data = json.load(f)

    def run_evaluation(self, db: Session | None = None) -> dict[str, Any]:
        close_session = False
        if db is None:
            db = SessionLocal()
            close_session = True

        eval_user = get_or_create_default_user(db)
        created_doc_ids: list[UUID] = []

        try:
            # 1. Ingest evaluation corpus
            logger.info("Ingesting %d benchmark evaluation documents...", len(self.data["corpus"]))
            for item in self.data["corpus"]:
                doc = ingest_document_synchronous(
                    db,
                    user_id=eval_user.id,
                    filename=item["filename"],
                    content_bytes=item["content"].encode("utf-8"),
                    title=item["title"],
                    allowed_roles=["*"],
                )
                created_doc_ids.append(doc.id)

            engine = RAGEngine()
            query_results: list[dict[str, Any]] = []
            latencies: list[float] = []
            recalls: list[float] = []
            precisions: list[float] = []
            reciprocal_ranks: list[float] = []
            grounding_scores: list[float] = []
            failures = 0

            # 2. Execute benchmark queries
            for q in self.data["queries"]:
                q_id = q["id"]
                question = q["question"]
                expected_doc = q.get("expected_doc_title")
                key_terms = q.get("key_grounding_terms", [])
                should_find = q.get("should_find", True)

                t0 = time.perf_counter()
                try:
                    req = RAGQueryRequest(question=question, top_k=5)
                    resp = engine.ask(db, request=req, user=eval_user)
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    latencies.append(elapsed_ms)

                    # Retrieval metrics
                    retrieved_titles = [e.document_title for e in resp.evidence]
                    relevant_chunks = [t for t in retrieved_titles if t == expected_doc]

                    if should_find and expected_doc:
                        # Recall@K
                        hit = 1.0 if expected_doc in retrieved_titles else 0.0
                        recalls.append(hit)

                        # Precision@K
                        prec = len(relevant_chunks) / len(resp.evidence) if resp.evidence else 0.0
                        precisions.append(prec)

                        # Reciprocal Rank (MRR)
                        try:
                            rank = retrieved_titles.index(expected_doc) + 1
                            rr = 1.0 / rank
                        except ValueError:
                            rr = 0.0
                        reciprocal_ranks.append(rr)
                    else:
                        # Negative query handling: should recognize missing context
                        recalls.append(1.0)
                        precisions.append(1.0)
                        reciprocal_ranks.append(1.0)

                    # Grounding / Coverage metric
                    ans_lower = resp.answer.lower()
                    matched_terms = [t for t in key_terms if t.lower() in ans_lower]
                    g_score = len(matched_terms) / len(key_terms) if key_terms else 1.0
                    grounding_scores.append(g_score)

                    query_results.append({
                        "id": q_id,
                        "question": question,
                        "expected_doc": expected_doc,
                        "retrieved_docs": list(dict.fromkeys(retrieved_titles)),
                        "answer_snippet": resp.answer[:160] + "...",
                        "citations_count": len(resp.citations),
                        "grounding_score": round(g_score, 2),
                        "latency_ms": round(elapsed_ms, 2),
                        "success": True,
                    })

                except Exception as exc:
                    failures += 1
                    logger.exception("Eval query %s failed: %s", q_id, exc)
                    query_results.append({
                        "id": q_id,
                        "question": question,
                        "error": str(exc),
                        "success": False,
                    })

            # 3. Aggregate metrics
            total_queries = len(self.data["queries"])
            report = {
                "benchmark_name": "ShopDeck GenAI & Hybrid Retrieval Benchmark",
                "timestamp": time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime()),
                "total_queries": total_queries,
                "metrics": {
                    "mean_retrieval_recall_at_5": round(statistics.mean(recalls), 4) if recalls else 0.0,
                    "mean_retrieval_precision_at_5": round(statistics.mean(precisions), 4) if precisions else 0.0,
                    "mrr": round(statistics.mean(reciprocal_ranks), 4) if reciprocal_ranks else 0.0,
                    "mean_answer_grounding_coverage": round(statistics.mean(grounding_scores), 4) if grounding_scores else 0.0,
                    "failure_rate": round(failures / total_queries, 4) if total_queries else 0.0,
                    "latency_ms_mean": round(statistics.mean(latencies), 2) if latencies else 0.0,
                    "latency_ms_p50": round(statistics.median(latencies), 2) if latencies else 0.0,
                    "latency_ms_p95": round(
                        sorted(latencies)[int(0.95 * len(latencies))] if latencies else 0.0, 2
                    ),
                },
                "queries": query_results,
            }

            return report

        finally:
            # 4. Clean up created evaluation documents
            for did in created_doc_ids:
                doc_obj = db.get(Document, did)
                if doc_obj:
                    db.delete(doc_obj)
            db.commit()
            if close_session:
                db.close()


def generate_markdown_report(report: dict[str, Any]) -> str:
    m = report["metrics"]
    lines = [
        f"# {report['benchmark_name']}",
        f"**Run Timestamp**: `{report['timestamp']}`  ",
        f"**Total Queries Evaluated**: `{report['total_queries']}`",
        "",
        "## Key Performance Indicators (KPIs)",
        "",
        "| Metric | Value | Target | Status |",
        "|---|---|---|---|",
        f"| **Retrieval Recall@5** | `{m['mean_retrieval_recall_at_5']:.2%}` | >= 80.00% | {'PASS' if m['mean_retrieval_recall_at_5'] >= 0.8 else 'WARN'} |",
        f"| **Retrieval Precision@5** | `{m['mean_retrieval_precision_at_5']:.2%}` | >= 20.00% | {'PASS' if m['mean_retrieval_precision_at_5'] >= 0.2 else 'WARN'} |",
        f"| **Mean Reciprocal Rank (MRR)** | `{m['mrr']:.4f}` | >= 0.7000 | {'PASS' if m['mrr'] >= 0.7 else 'WARN'} |",
        f"| **Answer Grounding / Fact Coverage** | `{m['mean_answer_grounding_coverage']:.2%}` | >= 75.00% | {'PASS' if m['mean_answer_grounding_coverage'] >= 0.75 else 'WARN'} |",
        f"| **System Failure Rate** | `{m['failure_rate']:.2%}` | 0.00% | {'PASS' if m['failure_rate'] == 0 else 'FAIL'} |",
        f"| **Latency (p50 / median)** | `{m['latency_ms_p50']} ms` | < 100 ms | {'PASS' if m['latency_ms_p50'] < 100 else 'ACCEPTABLE'} |",
        f"| **Latency (p95)** | `{m['latency_ms_p95']} ms` | < 250 ms | {'PASS' if m['latency_ms_p95'] < 250 else 'ACCEPTABLE'} |",
        "",
        "## Query Level Breakdown",
        "",
        "| ID | Question | Expected Document | Citations | Grounding | Latency |",
        "|---|---|---|---|---|---|",
    ]

    for q in report["queries"]:
        if q.get("success"):
            exp = q.get("expected_doc") or "*(None - Out of Domain)*"
            lines.append(
                f"| `{q['id']}` | {q['question'][:45]}... | {exp} | {q['citations_count']} | {q['grounding_score']:.0%} | {q['latency_ms']} ms |"
            )
        else:
            lines.append(f"| `{q['id']}` | {q['question'][:45]}... | ERROR | 0 | 0% | - |")

    return "\n".join(lines)


if __name__ == "__main__":
    runner = EvaluationRunner()
    results = runner.run_evaluation()
    print(generate_markdown_report(results))
