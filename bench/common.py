"""
Shared benchmark plumbing: isolated-database safety (same rules as the test
suite), environment capture, peak-RSS sampling, statement counting.
"""
from __future__ import annotations

import json
import os
import platform
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
RESULTS = Path(__file__).resolve().parent / "results"
sys.path.insert(0, str(BACKEND))


def prepare_database(reset: bool = True):
    """Validate TEST_DATABASE_URL exactly like the test suite, then (optionally)
    rebuild the schema from migrations. Must run before importing app modules."""
    if not os.environ.get("TEST_DATABASE_URL"):
        raise SystemExit("Benchmarks run only against the isolated test database: set TEST_DATABASE_URL (README: Tests)")
    os.environ.setdefault("LOG_LEVEL", "WARNING")
    os.environ.setdefault("LOG_FORMAT", "text")
    from tests import conftest  # validates + overrides DATABASE_URL
    from sqlalchemy import create_engine

    if reset:
        engine = create_engine(conftest.TEST_DATABASE_URL)
        runner = conftest.MigrationRunner(engine)
        runner.reset_schema()
        runner.upgrade("head")
        engine.dispose()
    return conftest.TEST_DATABASE_URL


def environment() -> dict:
    import psutil
    from sqlalchemy import text

    from app.database.session import SessionLocal

    with SessionLocal() as s:
        pg_version = s.execute(text("SHOW server_version")).scalar_one()
        settings = {name: s.execute(text(f"SHOW {name}")).scalar_one()
                    for name in ("shared_buffers", "work_mem", "effective_cache_size", "max_parallel_workers_per_gather")}
        vector = s.execute(text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")).scalar_one()
    return {
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "os": platform.platform(),
        "python": platform.python_version(),
        "cpu": platform.processor() or platform.machine(),
        "logical_cpus": psutil.cpu_count(logical=True),
        "physical_cpus": psutil.cpu_count(logical=False),
        "ram_gb": round(psutil.virtual_memory().total / 2**30, 1),
        "postgres": pg_version,
        "pgvector": vector,
        "postgres_settings": settings,
        "database_host": "docker-compose.test.yml container (pgvector/pgvector:pg16, tmpfs data dir)",
    }


class PeakRSS:
    """Samples this process's resident set size every `interval` seconds."""

    def __init__(self, interval: float = 0.02):
        import psutil

        self._proc = psutil.Process()
        self._interval = interval
        self._stop = threading.Event()
        self.baseline = self.peak = self._proc.memory_info().rss

    def _run(self):
        while not self._stop.is_set():
            self.peak = max(self.peak, self._proc.memory_info().rss)
            self._stop.wait(self._interval)

    def __enter__(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join()
        self.peak = max(self.peak, self._proc.memory_info().rss)

    @property
    def delta_mb(self) -> float:
        return round((self.peak - self.baseline) / 2**20, 1)


@contextmanager
def count_statements():
    from sqlalchemy import event

    from app.database.session import engine

    counter = {"n": 0}

    def on_execute(conn, cursor, statement, parameters, context, executemany):
        counter["n"] += 1
    event.listen(engine, "before_cursor_execute", on_execute)
    try:
        yield counter
    finally:
        event.remove(engine, "before_cursor_execute", on_execute)


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return float("nan")
    k = (len(ordered) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def save(name: str, payload: dict) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"{name}.json"
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    return path
