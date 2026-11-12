"""
Automated regression test executing the deterministic evaluation suite.
Validates retrieval precision/recall, citation grounding, latency, and zero failure rate.
"""
import pytest
from app.database.session import SessionLocal
from app.evaluation.evaluator import EvaluationRunner, generate_markdown_report

pytestmark = pytest.mark.db  # isolated test DB only; see tests/conftest.py


@pytest.fixture
def db_session():
    session = SessionLocal()
    yield session
    session.close()


def test_evaluation_pipeline_metrics(db_session):
    runner = EvaluationRunner()
    report = runner.run_evaluation(db=db_session)

    m = report["metrics"]
    assert m["failure_rate"] == 0.0, f"Expected 0% failures, got {m['failure_rate']}"
    assert m["mean_retrieval_recall_at_5"] >= 0.75, f"Recall too low: {m['mean_retrieval_recall_at_5']}"
    assert m["mean_answer_grounding_coverage"] >= 0.75, f"Grounding coverage too low: {m['mean_answer_grounding_coverage']}"
    assert m["mrr"] >= 0.70, f"MRR too low: {m['mrr']}"
    assert m["latency_ms_mean"] < 1000.0, f"Latency too high: {m['latency_ms_mean']} ms"

    # Verify markdown generation
    md = generate_markdown_report(report)
    assert "# ShopDeck GenAI & Hybrid Retrieval Benchmark" in md
    assert "PASS" in md
