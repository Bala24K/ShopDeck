"""
Durable job queue: claiming, leases, retries, dead-lettering, idempotency,
competing workers, crash recovery. Runs against the isolated test database.

Delivery is at-least-once; these tests check that re-delivery never produces
duplicate effects (documents, catalogue rows) and that every job ends in an
accurate state.
"""
from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update

from app.database.session import SessionLocal
from app.jobs import queue
from app.jobs.worker import Worker
from app.models.document import Document
from app.models.job import Job, JobStatus
from app.models.store import ConnectorType, RefreshResult, Store, StoreRefresh, StoreStatus
from app.models.user import User
from app.services import document_service

pytestmark = pytest.mark.db

BACKEND_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture
def db():
    session = SessionLocal()
    yield session
    session.close()


@pytest.fixture
def user(db):
    u = User(email=f"jobs-{uuid.uuid4()}@shopdeck.local")
    db.add(u)
    db.commit()
    return u


@pytest.fixture
def fast_retries(monkeypatch):
    monkeypatch.setattr(queue.settings, "job_backoff_base_seconds", 0.0)


def enqueue_text(db, user, n=1, *, key_prefix=None, max_attempts=None, body="Durable queues decouple ingestion from requests."):
    jobs = []
    for i in range(n):
        job, _ = queue.enqueue(
            db, job_type="text_ingestion", user_id=user.id,
            payload={"filename": f"doc-{i}.txt", "title": f"Doc {i}", "allowed_roles": ["*"]},
            payload_blob=f"{body} #{i}".encode(), max_attempts=max_attempts,
            idempotency_key=f"{key_prefix}-{i}" if key_prefix else None,
        )
        jobs.append(job.id)
    return jobs


def job(db, job_id) -> Job:
    db.expire_all()
    return db.get(Job, job_id)


def document_count(db) -> int:
    return db.execute(select(func.count()).select_from(Document)).scalar_one()


# ---------------------------------------------------------------- unit-ish

def test_backoff_grows_exponentially_with_bounded_jitter(monkeypatch):
    monkeypatch.setattr(queue.settings, "job_backoff_base_seconds", 2.0)
    monkeypatch.setattr(queue.settings, "job_backoff_cap_seconds", 60.0)
    rng = random.Random(7)
    for attempt, ceiling in [(1, 2.0), (2, 4.0), (3, 8.0), (4, 16.0), (10, 60.0)]:
        samples = [queue.backoff_seconds(attempt, rng=rng) for _ in range(200)]
        assert min(samples) >= ceiling / 2 and max(samples) <= ceiling
        assert len({round(s, 6) for s in samples}) > 1  # jittered


# ---------------------------------------------------------------- happy path + idempotency

def test_duplicate_submissions_return_the_active_job(db, user):
    first = enqueue_text(db, user, key_prefix="same")[0]
    again, created = queue.enqueue(db, job_type="text_ingestion", user_id=user.id, payload={}, idempotency_key="same-0")
    assert again.id == first and created is False
    assert db.execute(select(func.count()).select_from(Job)).scalar_one() == 1

    assert Worker(poll_interval=0).drain() == 1
    assert job(db, first).status == JobStatus.COMPLETED
    assert document_count(db) == 1

    # Once finished, the same key may be submitted again (e.g. the next refresh).
    newer, created = queue.enqueue(db, job_type="text_ingestion", user_id=user.id, payload={}, idempotency_key="same-0")
    assert created is True and newer.id != first


def test_document_is_only_visible_after_the_job_commits(db, user, monkeypatch):
    """No 'processing' document ever exists: it is inserted ready inside the
    transaction that also completes the job."""
    observed = []
    original = queue.complete

    def spy(session, lease, **kwargs):
        with SessionLocal() as other:  # a concurrent reader, outside the handler's transaction
            observed.append(other.execute(select(func.count()).select_from(Document)).scalar_one())
        return original(session, lease, **kwargs)
    monkeypatch.setattr(queue, "complete", spy)

    job_id = enqueue_text(db, user)[0]
    Worker(poll_interval=0).drain()

    assert observed == [0], "the document must not be visible before its job commits"
    j = job(db, job_id)
    assert j.status == JobStatus.COMPLETED and j.progress == 100
    doc = db.get(Document, uuid.UUID(j.resource_id))
    assert doc.status == "ready" and len(doc.chunks) >= 1


def test_failure_inside_the_document_transaction_leaves_no_orphan(db, user, monkeypatch, fast_retries):
    def boom(session, lease, **kwargs):
        raise RuntimeError("database hiccup after chunks were flushed")
    monkeypatch.setattr(queue, "complete", boom)

    job_id = enqueue_text(db, user, max_attempts=2)[0]
    Worker(poll_interval=0).drain()

    assert document_count(db) == 0
    j = job(db, job_id)
    assert j.status == JobStatus.DEAD and j.attempts == 2
    assert "hiccup" in j.last_error


def test_permanent_errors_are_not_retried(db, user):
    job_id, _ = queue.enqueue(db, job_type="document_ingestion", user_id=user.id,
                              payload={"filename": "x.unknown_ext"}, payload_blob=b"\x00\x01")
    Worker(poll_interval=0).drain()
    j = job(db, job_id.id)
    assert j.status == JobStatus.FAILED and j.attempts == 1
    assert "No ingestion connector available" in j.error_message


# ---------------------------------------------------------------- retries / dead letter / manual retry

def test_retry_exhaustion_dead_letters_then_manual_retry_succeeds(db, user, monkeypatch, fast_retries):
    class Flaky:
        def embed_documents(self, texts):
            raise ConnectionError("embedding service unavailable")
    monkeypatch.setattr(document_service, "get_embedding_provider", lambda: Flaky())

    job_id = enqueue_text(db, user, max_attempts=3)[0]
    worker = Worker(poll_interval=0)
    assert worker.drain() == 3

    j = job(db, job_id)
    assert j.status == JobStatus.DEAD and j.attempts == 3
    assert j.error_message.startswith("Retries exhausted after 3 attempts")
    assert "embedding service unavailable" in j.last_error
    assert document_count(db) == 0

    monkeypatch.undo()  # the dependency recovers
    retried = queue.manual_retry(db, job_id)
    assert retried.status == JobStatus.PENDING and retried.attempts == 0
    assert Worker(poll_interval=0).drain() == 1
    assert job(db, job_id).status == JobStatus.COMPLETED
    assert document_count(db) == 1


def test_retry_is_scheduled_in_the_future_with_backoff(db, user, monkeypatch):
    monkeypatch.setattr(queue.settings, "job_backoff_base_seconds", 30.0)

    class Flaky:
        def embed_documents(self, texts):
            raise TimeoutError("slow")
    monkeypatch.setattr(document_service, "get_embedding_provider", lambda: Flaky())

    job_id = enqueue_text(db, user)[0]
    worker = Worker(poll_interval=0)
    assert worker.drain() == 1  # second attempt is not due yet
    j = job(db, job_id)
    now = db.execute(select(queue.DB_NOW)).scalar_one()
    assert j.status == JobStatus.PENDING and j.attempts == 1
    assert 14.0 <= (j.run_after - now).total_seconds() <= 30.5


def test_retry_api_requeues_dead_jobs_and_rejects_others(db, fast_retries, monkeypatch):
    from app.main import app
    from app.services.current_user import get_or_create_default_user

    owner = get_or_create_default_user(db)  # the API's user while auth is not required

    class Flaky:
        def embed_documents(self, texts):
            raise ConnectionError("down")
    monkeypatch.setattr(document_service, "get_embedding_provider", lambda: Flaky())
    dead_id = enqueue_text(db, owner, max_attempts=1)[0]
    Worker(poll_interval=0).drain()
    assert job(db, dead_id).status == JobStatus.DEAD
    monkeypatch.undo()

    client = TestClient(app)
    resp = client.post(f"/jobs/{dead_id}/retry")
    assert resp.status_code == 200 and resp.json()["status"] == "pending" and resp.json()["attempts"] == 0
    assert client.post(f"/jobs/{dead_id}/retry").status_code == 409  # pending: not retryable by hand
    Worker(poll_interval=0).drain()
    assert client.get(f"/jobs/{dead_id}").json()["status"] == "completed"
    assert client.post(f"/jobs/{dead_id}/retry").status_code == 409  # completed

    stranger = User(email=f"other-{uuid.uuid4()}@shopdeck.local")
    db.add(stranger)
    db.commit()
    foreign = enqueue_text(db, stranger)[0]
    assert client.get(f"/jobs/{foreign}").status_code == 403


# ---------------------------------------------------------------- leases / crashes

def test_expired_lease_is_reclaimed_and_the_zombie_cannot_commit(db, user):
    job_id = enqueue_text(db, user)[0]
    with SessionLocal() as s:
        zombie = queue.claim(s, "zombie-host:1:dead", lease_seconds=60)
    assert zombie.job_id == job_id and zombie.attempt == 1

    # The zombie stops renewing (e.g. it froze). Expire its lease.
    db.execute(update(Job).where(Job.id == job_id).values(lease_expires_at=text("timezone('utc', now()) - interval '1 second'")))
    db.commit()

    assert Worker(poll_interval=0).drain() == 1
    j = job(db, job_id)
    assert j.status == JobStatus.COMPLETED and j.attempts == 2
    assert "lost its lease" in j.last_error

    # The zombie wakes up and tries to finish its attempt: fenced out, nothing written.
    with pytest.raises(queue.LeaseLost):
        document_service.ingest_document_for_job(zombie, user_id=user.id, filename="doc-0.txt",
                                                 content_bytes=b"late duplicate", title="Doc 0")
    assert document_count(db) == 1
    with SessionLocal() as s:
        assert queue.fail(s, zombie, "late failure", permanent=True) == ""  # can't overwrite either
    assert job(db, job_id).status == JobStatus.COMPLETED


def test_lease_expiry_on_final_attempt_dead_letters(db, user):
    job_id = enqueue_text(db, user, max_attempts=1)[0]
    with SessionLocal() as s:
        queue.claim(s, "doomed:1:x")
    db.execute(update(Job).where(Job.id == job_id).values(lease_expires_at=text("timezone('utc', now()) - interval '1 second'")))
    db.commit()

    assert Worker(poll_interval=0).drain() == 0  # nothing claimable; the reaper dead-letters it
    j = job(db, job_id)
    assert j.status == JobStatus.DEAD and "final attempt" in j.error_message


def test_lease_is_renewed_while_a_long_job_runs(db, user, monkeypatch):
    seen_expiries = []

    def slow_handler(lease, session_factory):
        for _ in range(3):
            time.sleep(0.6)
            with session_factory() as s:
                seen_expiries.append(s.execute(select(Job.lease_expires_at).where(Job.id == lease.job_id)).scalar_one())
        return {"ok": True}

    job_id, _ = queue.enqueue(db, job_type="slow", user_id=user.id, payload={})
    worker = Worker(poll_interval=0, lease_seconds=1, heartbeat_seconds=0.2, handlers={"slow": slow_handler})
    worker.start()
    try:
        worker.drain()
    finally:
        worker.shutdown()
    assert job(db, job_id.id).status == JobStatus.COMPLETED  # ran 1.8s on a 1s lease without being reclaimed
    assert seen_expiries == sorted(seen_expiries) and seen_expiries[-1] > seen_expiries[0]


def test_competing_workers_never_double_process(db, user, monkeypatch):
    job_ids = enqueue_text(db, user, n=24)
    executed = []
    lock = threading.Lock()
    original = document_service.ingest_document_for_job

    def counting(lease, **kwargs):
        with lock:
            executed.append(lease.job_id)
        return original(lease, **kwargs)
    monkeypatch.setattr(document_service, "ingest_document_for_job", counting)

    workers = [Worker(poll_interval=0) for _ in range(4)]
    threads = [threading.Thread(target=w.drain) for w in workers]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert sorted(executed) == sorted(job_ids), "every job ran exactly once in the absence of failures"
    rows = db.execute(select(Job.status, Job.attempts).where(Job.id.in_(job_ids))).all()
    assert all(r.status == JobStatus.COMPLETED and r.attempts == 1 for r in rows)
    assert document_count(db) == 24
    assert sum(w.processed for w in workers) == 24


def test_pending_jobs_survive_a_worker_restart_and_heartbeats_are_reported(db, user):
    enqueue_text(db, user, n=5)  # submitted while no worker is running

    status = queue.queue_status(db)
    assert status["counts"]["pending"] == 5 and status["workers_alive"] == 0

    worker = Worker(poll_interval=0)
    worker.start()
    try:
        alive = queue.queue_status(db)
        assert alive["workers_alive"] == 1 and alive["workers"][0]["worker_id"] == worker.worker_id
        assert worker.drain() == 5
    finally:
        worker.shutdown()
    final = queue.queue_status(db)
    assert final["counts"]["completed"] == 5 and final["workers"] == []


class _HangingShopify(BaseHTTPRequestHandler):
    """First /products.json request hangs (the worker gets killed during it);
    later requests answer normally."""
    calls = 0
    release = threading.Event()

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.startswith("/products.json"):
            type(self).calls += 1
            if type(self).calls == 1:
                type(self).release.wait(timeout=60)
            body = json.dumps({"products": [
                {"id": 1, "handle": "a", "title": "Alpha", "variants": [{"id": 11, "price": "5.00", "available": True}]},
                {"id": 2, "handle": "b", "title": "Beta", "variants": [{"id": 22, "price": "6.00", "available": True}]},
            ]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()


def test_worker_process_killed_mid_refresh_is_recovered(db, user, monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _HangingShopify)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    proc = None
    try:
        store = Store(user_id=user.id, name="Hanging", url=base, domain=f"127.0.0.1:{server.server_port}",
                      connector_type=ConnectorType.SHOPIFY_JSON, status=StoreStatus.PENDING)
        db.add(store)
        db.commit()
        from app.services import store_service
        refresh_job, _ = store_service.enqueue_refresh(db, store_id=store.id, user_id=user.id)
        job_id, store_id = refresh_job.id, store.id

        env = dict(os.environ, JOB_LEASE_SECONDS="3", WORKER_HEARTBEAT_SECONDS="1", WORKER_POLL_INTERVAL_SECONDS="0.2",
                   ALLOW_PRIVATE_NETWORK_FETCH="true", LOG_FORMAT="text")
        proc = subprocess.Popen([sys.executable, "-m", "app.worker"], cwd=BACKEND_DIR, env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        deadline = time.time() + 30
        while time.time() < deadline and _HangingShopify.calls == 0:
            time.sleep(0.1)
        assert _HangingShopify.calls == 1, "worker never started fetching"
        assert job(db, job_id).status == JobStatus.PROCESSING
        db.expire_all()
        assert db.get(Store, store_id).status == StoreStatus.PARSING

        proc.kill()  # hard kill: no cleanup, no lease release
        proc.wait(timeout=10)
        _HangingShopify.release.set()

        # The lease (3s) is no longer renewed; wait for it to expire.
        deadline = time.time() + 15
        while time.time() < deadline:
            expired = db.execute(text(
                "SELECT lease_expires_at < timezone('utc', now()) FROM jobs WHERE id = :id"), {"id": job_id}).scalar_one()
            db.commit()
            if expired:
                break
            time.sleep(0.2)
        assert expired

        # the recovered refresh, then the product-knowledge sync it queued on commit
        assert Worker(poll_interval=0).drain() == 2
        knowledge = db.execute(select(Job).where(Job.job_type == "knowledge_sync_store")).scalars().all()
        assert len(knowledge) == 1 and knowledge[0].status == JobStatus.COMPLETED

        j = job(db, job_id)
        assert j.status == JobStatus.COMPLETED and j.attempts == 2
        assert j.result_json["result"] == "success"
        db.expire_all()
        s = db.get(Store, store_id)
        assert s.status == StoreStatus.READY and s.product_count == 2 and s.current_refresh_id is None
        runs = db.execute(select(StoreRefresh).where(StoreRefresh.store_id == store_id).order_by(StoreRefresh.started_at)).scalars().all()
        assert [r.result for r in runs] == [RefreshResult.FAILED, RefreshResult.SUCCESS]
        assert "same job lost its lease" in runs[0].error_message
    finally:
        _HangingShopify.release.set()
        if proc and proc.poll() is None:
            proc.kill()
        server.shutdown()
        _HangingShopify.calls = 0
        _HangingShopify.release = threading.Event()


def test_store_refresh_api_enqueues_one_job_per_store(db, user):
    from app.main import app

    client = TestClient(app)
    with SessionLocal() as s:
        from app.services.current_user import get_or_create_default_user
        owner = get_or_create_default_user(s)
        store = Store(user_id=owner.id, name="S", url="https://shop.example", domain="shop.example",
                      connector_type=ConnectorType.SHOPIFY_JSON, status=StoreStatus.READY)
        s.add(store)
        s.commit()
        store_id = store.id

    first = client.post(f"/stores/{store_id}/refresh")
    second = client.post(f"/stores/{store_id}/refresh")
    assert first.status_code == second.status_code == 202
    assert first.json()["job_id"] == second.json()["job_id"]
    assert first.json()["deduplicated"] is False and second.json()["deduplicated"] is True

    status = client.get("/jobs/queue/status").json()
    assert status["counts"]["pending"] == 1
    listed = client.get("/jobs", params={"job_type": "store_refresh"}).json()
    assert [j["id"] for j in listed["items"]] == [first.json()["job_id"]]
