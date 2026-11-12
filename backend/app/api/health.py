"""
Health endpoints.

  /livez   the process is up and serving (no dependencies). Restart if this fails.
  /readyz  the API can do useful work: database reachable AND schema at the
           Alembic head (a half-migrated database is "not ready"). Worker
           availability is reported but does not fail readiness — the API can
           still accept work, which queues durably until a worker returns.
  /health  backwards-compatible summary (always 200).
"""
from functools import lru_cache

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.database.session import get_db

router = APIRouter(tags=["health"])


@lru_cache
def expected_schema_head() -> str | None:
    from pathlib import Path

    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "alembic"))
    return ScriptDirectory.from_config(cfg).get_current_head()


@router.get("/livez")
def livez():
    return {"status": "ok"}


@router.get("/readyz")
def readyz(db: Session = Depends(get_db)):
    checks: dict = {}
    ready = True
    try:
        db.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        return JSONResponse(status_code=503, content={"status": "not_ready", "checks": {"database": f"error: {type(exc).__name__}"}})

    try:
        current = db.execute(text("SELECT version_num FROM alembic_version")).scalar_one_or_none()
    except Exception:  # noqa: BLE001
        db.rollback()
        current = None
    head = expected_schema_head()
    checks["schema"] = {"current": current, "expected": head}
    if current != head:
        ready = False

    try:
        alive = db.execute(text(
            "SELECT count(*) FROM worker_heartbeats WHERE last_seen_at > timezone('utc', now()) - interval '30 seconds'"
        )).scalar_one()
        checks["workers_alive"] = alive
    except Exception:  # noqa: BLE001
        db.rollback()
        checks["workers_alive"] = None

    return JSONResponse(status_code=200 if ready else 503, content={"status": "ready" if ready else "not_ready", "checks": checks})


@router.get("/health")
def health(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:  # noqa: BLE001
        db_ok = False
    return {"status": "ok" if db_ok else "degraded", "database": db_ok}
