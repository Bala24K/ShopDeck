"""
Prometheus metrics.

Process-local metrics (HTTP latency, search latency, job outcomes, ingestion
throughput) are recorded where the work happens. The API exposes them at
GET /metrics; the worker exposes its own on WORKER_METRICS_PORT (default
9101), because counters live in the process that increments them.

Queue depth/age and DB pool utilization are gathered at scrape time by
collectors, so they are correct no matter which process did the work.
"""
from __future__ import annotations

import logging

from prometheus_client import Counter, Gauge, Histogram
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import REGISTRY, Collector

logger = logging.getLogger("shopdeck.metrics")

HTTP_LATENCY = Histogram(
    "shopdeck_http_request_duration_seconds", "HTTP request latency",
    ["method", "route", "status"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
SEARCH_LATENCY = Histogram(
    "shopdeck_search_duration_seconds", "Search latency (retrieval + serialization)", ["kind"],
    buckets=(0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2),
)
JOBS = Counter("shopdeck_jobs_total", "Job attempts by outcome", ["job_type", "outcome"])
JOB_DURATION = Histogram(
    "shopdeck_job_duration_seconds", "Job attempt duration", ["job_type"],
    buckets=(0.01, 0.05, 0.1, 0.5, 1, 2.5, 5, 10, 30, 60, 300),
)
INGEST_PRODUCTS = Counter("shopdeck_ingest_products_total", "Products written by refreshes", ["kind"])  # changed | unchanged
REFRESH_DURATION = Histogram(
    "shopdeck_refresh_write_duration_seconds", "Catalogue transaction duration", ["write_path"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60),
)
LAST_REFRESH_RATE = Gauge("shopdeck_refresh_last_products_per_second", "Products/s of the most recent catalogue write")


def record_job(job_type: str, outcome: str, seconds: float) -> None:
    JOBS.labels(job_type=job_type, outcome=outcome).inc()
    JOB_DURATION.labels(job_type=job_type).observe(seconds)


def record_refresh_write(write_path: str, seconds: float, changed: int, unchanged: int) -> None:
    REFRESH_DURATION.labels(write_path=write_path).observe(seconds)
    INGEST_PRODUCTS.labels(kind="changed").inc(changed)
    INGEST_PRODUCTS.labels(kind="unchanged").inc(unchanged)
    if seconds > 0:
        LAST_REFRESH_RATE.set((changed + unchanged) / seconds)


class _StateCollector(Collector):
    """Queue depth/age and connection-pool utilization, read at scrape time."""

    def collect(self):
        from app.database.session import SessionLocal, engine
        from app.jobs.queue import queue_status

        pool = engine.pool
        pool_family = GaugeMetricFamily("shopdeck_db_pool_connections", "SQLAlchemy pool connections", labels=["state"])
        for state, fn in (("checked_out", "checkedout"), ("size", "size"), ("overflow", "overflow"), ("idle", "checkedin")):
            if hasattr(pool, fn):
                pool_family.add_metric([state], float(getattr(pool, fn)()))
        yield pool_family

        try:
            with SessionLocal() as s:
                status = queue_status(s)
        except Exception:  # noqa: BLE001 - a scrape must not fail because the DB is briefly down
            logger.warning("queue metrics unavailable", exc_info=True)
            return
        depth = GaugeMetricFamily("shopdeck_jobs_queue_depth", "Jobs by status", labels=["status"])
        for state, count in status["counts"].items():
            depth.add_metric([state], float(count))
        yield depth
        yield GaugeMetricFamily("shopdeck_jobs_oldest_due_age_seconds", "Age of the oldest due pending job",
                                value=status["oldest_due_pending_age_seconds"])
        yield GaugeMetricFamily("shopdeck_jobs_expired_leases", "Processing jobs whose lease expired", value=status["expired_leases"])
        yield GaugeMetricFamily("shopdeck_workers_alive", "Workers with a recent heartbeat", value=status["workers_alive"])


_state_registered = False


def register_state_collector() -> None:
    global _state_registered
    if not _state_registered:
        REGISTRY.register(_StateCollector())
        _state_registered = True
