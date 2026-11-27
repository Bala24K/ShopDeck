"""
Worker process for the durable job queue.

    python -m app.worker            # run until SIGINT/SIGTERM
    python -m app.worker --drain    # process everything due, then exit

Loop: dead-letter expired final attempts -> claim one job (SKIP LOCKED) ->
run its handler while a keepalive thread renews the lease and the worker
heartbeat -> record completed / retry / failed / dead (all fenced on the
lease). On SIGTERM the current job is allowed to finish; if the process is
killed instead, the lease expires and another worker reclaims the job.
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import threading
import time
from datetime import datetime

from app.database.session import SessionLocal
from app.jobs import queue
from app.jobs.handlers import COMPLETED, HANDLERS

logger = logging.getLogger("shopdeck.worker")


class Worker:
    def __init__(self, *, worker_id: str | None = None, session_factory=SessionLocal, handlers=None,
                 lease_seconds: int | None = None, poll_interval: float | None = None,
                 heartbeat_seconds: float | None = None):
        self.worker_id = worker_id or queue.new_worker_id()
        self.session_factory = session_factory
        self.handlers = handlers or HANDLERS
        self.lease_seconds = lease_seconds or queue.settings.job_lease_seconds
        self.poll_interval = poll_interval if poll_interval is not None else queue.settings.worker_poll_interval_seconds
        self.heartbeat_seconds = heartbeat_seconds or queue.settings.worker_heartbeat_seconds
        self.started_at = datetime.utcnow()
        self.stop_event = threading.Event()
        self.processed = 0
        self.failed = 0
        self._current: queue.Lease | None = None
        self._lease_lost = threading.Event()
        self._keepalive_stop = threading.Event()
        self._keepalive: threading.Thread | None = None

    # ---- keepalive: heartbeat + lease renewal ---------------------------------
    def _keepalive_loop(self) -> None:
        interval = min(self.heartbeat_seconds, self.lease_seconds / 3)
        while not self._keepalive_stop.wait(interval):
            self._beat()

    def _beat(self) -> None:
        try:
            with self.session_factory() as s:
                lease = self._current
                if lease is not None and not self._lease_lost.is_set():
                    if not queue.renew(s, lease, lease_seconds=self.lease_seconds):
                        logger.warning("Worker %s lost the lease on job %s", self.worker_id, lease.job_id)
                        self._lease_lost.set()
                queue.heartbeat(s, self.worker_id, started_at=self.started_at,
                                current_job_id=lease.job_id if lease else None,
                                processed=self.processed, failed=self.failed)
        except Exception:  # noqa: BLE001 - a transient DB blip must not kill the keepalive thread
            logger.exception("Worker %s keepalive failed", self.worker_id)

    def start(self) -> None:
        self._beat()
        self._keepalive = threading.Thread(target=self._keepalive_loop, name="worker-keepalive", daemon=True)
        self._keepalive.start()

    def shutdown(self) -> None:
        self._keepalive_stop.set()
        if self._keepalive:
            self._keepalive.join(timeout=5)
        try:
            with self.session_factory() as s:
                queue.remove_heartbeat(s, self.worker_id)
        except Exception:  # noqa: BLE001
            logger.exception("Could not remove heartbeat for %s", self.worker_id)

    # ---- one iteration ------------------------------------------------------
    def run_once(self) -> bool:
        """Claim and execute at most one job. Returns False if nothing was due."""
        with self.session_factory() as s:
            reaped = queue.reap_expired(s)
            if reaped:
                logger.warning("Dead-lettered %s job(s) whose final attempt lost its lease", reaped)
            lease = queue.claim(s, self.worker_id, lease_seconds=self.lease_seconds)
        if lease is None:
            return False
        self._execute(lease)
        return True

    def _execute(self, lease: queue.Lease) -> None:
        self._current = lease
        self._lease_lost.clear()
        log = logging.LoggerAdapter(logger, {"job_id": str(lease.job_id), "job_type": lease.job_type, "attempt": lease.attempt})
        started = time.perf_counter()
        status = "completed"
        try:
            handler = self.handlers.get(lease.job_type)
            if handler is None:
                raise queue.PermanentJobError(f"no handler registered for job type {lease.job_type!r}")
            result = handler(lease, self.session_factory)
            if result is not COMPLETED:
                result = dict(result or {})
                resource_id = result.pop("_resource_id", None)
                with self.session_factory() as s:
                    queue.complete(s, lease, result=result, resource_id=resource_id)
                    s.commit()
            self.processed += 1
        except queue.LeaseLost:
            status = "lease_lost"
            log.warning("Job %s attempt %s lost its lease; result discarded", lease.job_id, lease.attempt)
        except queue.PermanentJobError as exc:
            self.failed += 1
            with self.session_factory() as s:
                status = queue.fail(s, lease, exc, permanent=True) or "lease_lost"
            log.warning("Job %s failed permanently: %s", lease.job_id, exc)
        except Exception as exc:  # noqa: BLE001 - every other error is treated as transient
            self.failed += 1
            with self.session_factory() as s:
                status = queue.fail(s, lease, exc, permanent=False) or "lease_lost"
            log.warning("Job %s attempt %s/%s failed (%s): %s", lease.job_id, lease.attempt, lease.max_attempts, status, exc,
                        exc_info=status == "dead")
        finally:
            self._current = None
            duration = time.perf_counter() - started
            try:
                from app.observability.metrics import record_job
                record_job(lease.job_type, status, duration)
            except Exception:  # noqa: BLE001 - metrics are optional
                pass
            log.info("Job %s (%s) finished as %s in %.3fs", lease.job_id, lease.job_type, status, duration)

    # ---- loops ----------------------------------------------------------------
    def run_forever(self) -> None:
        self.start()
        logger.info("Worker %s started", self.worker_id)
        try:
            while not self.stop_event.is_set():
                if not self.run_once():
                    self.stop_event.wait(self.poll_interval)
        finally:
            self.shutdown()
            logger.info("Worker %s stopped", self.worker_id)

    def drain(self, max_jobs: int | None = None) -> int:
        """Process jobs until none are due (or max_jobs). For tests, scripts, benchmarks."""
        done = 0
        while (max_jobs is None or done < max_jobs) and self.run_once():
            done += 1
        return done


def main(argv=None) -> None:
    from app.observability.logging import configure_logging

    configure_logging()
    parser = argparse.ArgumentParser(description="ShopDeck job worker")
    parser.add_argument("--drain", action="store_true", help="process all due jobs, then exit")
    parser.add_argument("--worker-id")
    args = parser.parse_args(argv)

    worker = Worker(worker_id=args.worker_id)
    metrics_port = int(os.environ.get("WORKER_METRICS_PORT", "9101"))
    if metrics_port and not args.drain:
        from prometheus_client import start_http_server
        start_http_server(metrics_port)  # job counters live in this process
    if args.drain:
        worker.start()
        try:
            print(f"processed {worker.drain()} job(s)")
        finally:
            worker.shutdown()
        return

    def request_stop(signum, _frame):
        logger.info("Worker %s received signal %s; finishing the current job", worker.worker_id, signum)
        worker.stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    _ensure_discovery_schedule()
    worker.run_forever()


def _ensure_discovery_schedule() -> None:
    """Keep exactly one pending discovery revalidation tick (idempotent; a
    lost tick is recreated whenever a worker starts)."""
    try:
        from app.database.session import SessionLocal
        from app.discovery import revalidation
        from app.services.current_user import get_or_create_default_user

        with SessionLocal() as s:
            if revalidation.ensure_scheduled(s, get_or_create_default_user(s).id, delay_seconds=60):
                logger.info("scheduled discovery revalidation")
    except Exception:  # noqa: BLE001 - scheduling must never stop the worker from starting
        logger.warning("could not schedule discovery revalidation", exc_info=True)


if __name__ == "__main__":
    main()
