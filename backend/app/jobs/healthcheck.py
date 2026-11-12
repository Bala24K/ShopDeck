"""
Container healthcheck for the worker: healthy iff a worker on this host has
written a heartbeat recently. Exit code 0/1 for Docker HEALTHCHECK.

    python -m app.jobs.healthcheck
"""
from __future__ import annotations

import socket
import sys

from sqlalchemy import text


def main() -> int:
    from app.database.session import SessionLocal

    try:
        with SessionLocal() as s:
            fresh = s.execute(text(
                "SELECT count(*) FROM worker_heartbeats WHERE hostname = :h "
                "AND last_seen_at > timezone('utc', now()) - interval '30 seconds'"
            ), {"h": socket.gethostname()}).scalar_one()
    except Exception as exc:  # noqa: BLE001
        print(f"unhealthy: {exc}")
        return 1
    print("healthy" if fresh else "unhealthy: no recent heartbeat")
    return 0 if fresh else 1


if __name__ == "__main__":
    sys.exit(main())
