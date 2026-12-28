"""Standalone background worker process for durable BankPropensity AI jobs."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import time
from pathlib import Path

from bankpropensity.artifacts import is_placeholder_secret, resolve_signing_key
from bankpropensity.db import Database, validate_postgres_runtime_role
from bankpropensity.jobs import (
    claim_next_job,
    cleanup_expired_guest_workspaces,
    execute_job,
    reclaim_stale_jobs,
    reconcile_deleting_resources,
)
from bankpropensity.logging_utils import configure_logging
from bankpropensity.storage import Storage
from bankpropensity.worker_health import write_worker_heartbeat

logger = logging.getLogger("bankpropensity.worker")
_STOP = False


def _handle_signal(_signum: int, _frame: object) -> None:
    global _STOP
    _STOP = True


def build_worker_dependencies() -> tuple[Database, Storage]:
    environment = os.environ.get("BANKPROPENSITY_ENV", "development").strip().lower()
    data_root = Path(os.environ.get("BANKPROPENSITY_INSTANCE", Path.cwd() / "instance")).resolve()
    default_db_url = f"sqlite:///{(data_root / 'bankpropensity.db').as_posix()}"
    web_db_url = os.environ.get("BANKPROPENSITY_DATABASE_URL", "").strip()
    worker_db_url = os.environ.get("BANKPROPENSITY_WORKER_DATABASE_URL", "").strip()
    if environment == "production":
        if not worker_db_url:
            raise RuntimeError(
                "Production workers require BANKPROPENSITY_WORKER_DATABASE_URL using the "
                "dedicated bankpropensity_worker_runtime role."
            )
        if web_db_url and worker_db_url == web_db_url:
            raise RuntimeError(
                "The worker DSN must be different from the web runtime DSN; use separate roles."
            )
        db_url = worker_db_url
    else:
        db_url = worker_db_url or web_db_url or default_db_url
    signing_key = resolve_signing_key(
        os.environ.get("BANKPROPENSITY_ARTIFACT_SIGNING_KEY"),
        environment=environment,
        key_path=data_root / ".artifact-signing-key",
    )
    encryption_key = os.environ.get("BANKPROPENSITY_STORAGE_ENCRYPTION_KEY")
    if environment in {"production", "demo"} and (
        not isinstance(encryption_key, str)
        or len(encryption_key) < 32
        or is_placeholder_secret(encryption_key)
    ):
        raise RuntimeError(
            "Production and public demo workers require "
            "BANKPROPENSITY_STORAGE_ENCRYPTION_KEY with at least 32 characters."
        )
    db = Database(
        db_url,
        require_tls=environment == "production",
        ca_file=os.environ.get("BANKPROPENSITY_POSTGRES_CA_FILE"),
    )
    if environment == "production" and db.backend != "postgres":
        raise RuntimeError("Production workers require PostgreSQL; SQLite is local-only.")
    if environment == "production" and not db.uses_postgres_pool:
        raise RuntimeError(
            "Production workers require psycopg-pool. Install the production extra "
            "with pip install '.[prod]'."
        )
    if environment == "production":
        validate_postgres_runtime_role(db, worker=True)
    return db, Storage(
        data_root,
        signing_key=signing_key,
        encryption_key=encryption_key,
    )


def run_worker_loop(
    db: Database,
    store: Storage,
    *,
    poll_interval: float = 1.0,
    once: bool = False,
) -> int:
    """Process queued jobs until stopped (or one job when ``once=True``)."""
    worker_id = f"{socket.gethostname()}:{os.getpid()}"
    processed = 0
    next_guest_cleanup = 0.0
    next_deletion_reconciliation = 0.0
    write_worker_heartbeat(db, worker_id)
    logger.info("Worker started worker_id=%s backend=%s", worker_id, db.backend)
    while not _STOP:
        try:
            if db.backend == "sqlite" and time.monotonic() >= next_guest_cleanup:
                expired = cleanup_expired_guest_workspaces(db, store)
                if expired:
                    logger.info("Expired %d inactive guest workspace(s)", expired)
                next_guest_cleanup = time.monotonic() + 300.0

            if db.backend == "sqlite" and time.monotonic() >= next_deletion_reconciliation:
                reconciled = reconcile_deleting_resources(db, store)
                if reconciled:
                    logger.info("Reconciled %d interrupted resource deletion(s)", reconciled)
                next_deletion_reconciliation = time.monotonic() + 60.0

            reclaimed = reclaim_stale_jobs(db)
            if reclaimed:
                logger.warning("Reclaimed %d stale running job(s)", reclaimed)
            job = claim_next_job(db, worker_id=worker_id)
            write_worker_heartbeat(db, worker_id)
            if job is None:
                if once:
                    break
                time.sleep(max(0.1, poll_interval))
                continue
            logger.info(
                "Claimed job_id=%s kind=%s org_id=%s",
                job["id"],
                job["kind"],
                job["organization_id"],
            )
            execute_job(db, store, job)
            processed += 1
            if once:
                break
        except Exception:
            logger.exception("Worker iteration failed; it will retry after a short delay.")
            if once:
                raise
            time.sleep(max(1.0, min(30.0, poll_interval * 5)))
    logger.info("Worker stopped worker_id=%s processed=%d", worker_id, processed)
    return processed


def main() -> None:
    parser = argparse.ArgumentParser(description="BankPropensity AI background job worker")
    parser.add_argument(
        "--once", action="store_true", help="Process at most one queued job and exit."
    )
    parser.add_argument(
        "--poll-interval", type=float, default=1.0, help="Idle poll interval in seconds."
    )
    args = parser.parse_args()

    configure_logging(level=os.environ.get("BANKPROPENSITY_LOG_LEVEL", "INFO"))
    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    db, store = build_worker_dependencies()
    run_worker_loop(db, store, poll_interval=args.poll_interval, once=args.once)


if __name__ == "__main__":
    main()
