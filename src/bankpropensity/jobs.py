"""Durable tenant-scoped background jobs with transactional outbox and idempotency."""

from __future__ import annotations

import hashlib
import io
import logging
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from bankpropensity.auth import record_audit_event
from bankpropensity.data.io import DatasetReadError, read_dataset
from bankpropensity.db import Database, json_dumps, json_loads, utcnow_iso
from bankpropensity.metrics_obs import metrics
from bankpropensity.modeling.exports import csv_bytes, metrics_xlsx_bytes
from bankpropensity.modeling.forecasting import run_time_series_forecast
from bankpropensity.modeling.governance import build_model_card
from bankpropensity.modeling.trainer import score_frame, train_models
from bankpropensity.modeling.unsupervised import run_unsupervised_analysis
from bankpropensity.reporting import build_decision_report
from bankpropensity.storage import Storage, new_id, validate_id
from bankpropensity.worker_health import write_worker_heartbeat

logger = logging.getLogger("bankpropensity.jobs")
ACTIVE_JOB_STATUSES = ("queued", "running")
STALE_HEARTBEAT_SECONDS = 300
HEARTBEAT_INTERVAL_SECONDS = 30
IDEMPOTENCY_TTL_HOURS = 24


class IdempotencyConflictError(ValueError):
    """Raised when an Idempotency-Key is reused with a different request payload."""


class JobCancelledError(RuntimeError):
    """Raised cooperatively when a job receives a cancellation request."""


class JobLeaseLostError(RuntimeError):
    """Raised when a worker attempts to mutate a job after its lease was reclaimed."""


def request_fingerprint(payload: dict[str, Any]) -> str:
    canonical = json_dumps(payload)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def enqueue_job(
    db: Database,
    *,
    organization_id: str,
    requested_by: str,
    kind: str,
    payload: dict[str, Any],
    dataset_id: str | None = None,
    model_run_id: str | None = None,
    idempotency_key: str | None = None,
    fingerprint_payload: dict[str, Any] | None = None,
    idempotency_ttl_hours: int | None = None,
    request_id: str | None = None,
    source_ip: str | None = None,
) -> dict[str, Any]:
    """Create a job AND its transactional outbox event in one ACID commit."""
    if kind not in {
        "train",
        "batch_score",
        "report_pdf",
        "metrics_xlsx",
        "unsupervised_analysis",
        "time_series_forecast",
    }:
        raise ValueError(f"Unsupported job kind: {kind}")

    clean_key = (idempotency_key or "").strip()[:128] or None
    fingerprint = request_fingerprint(
        {
            "kind": kind,
            "dataset_id": dataset_id,
            "model_run_id": model_run_id,
            "payload": payload if fingerprint_payload is None else fingerprint_payload,
        }
    )
    ttl_hours = (
        IDEMPOTENCY_TTL_HOURS
        if idempotency_ttl_hours is None
        else idempotency_ttl_hours
    )
    if (
        isinstance(ttl_hours, bool)
        or not isinstance(ttl_hours, int)
        or not 1 <= ttl_hours <= 24 * 365 * 10
    ):
        raise ValueError("Idempotency retention must be between 1 hour and 10 years.")

    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    expires_iso = (now + timedelta(hours=ttl_hours)).isoformat()

    with db.transaction(org_id=organization_id, user_id=requested_by, immediate=True) as s:
        if clean_key:
            existing = s.fetchone(
                "SELECT request_sha256, job_id, expires_at FROM idempotency_keys "
                "WHERE organization_id = ? AND user_id = ? AND idempotency_key = ?",
                (organization_id, requested_by, clean_key),
            )
            if existing and str(existing["expires_at"]) > now_iso:
                if str(existing["request_sha256"]) != fingerprint:
                    raise IdempotencyConflictError(
                        "This Idempotency-Key was already used for a different request payload."
                    )
                if existing.get("job_id"):
                    existing_job = s.fetchone(
                        "SELECT * FROM jobs WHERE organization_id = ? AND id = ?",
                        (organization_id, str(existing["job_id"])),
                    )
                    if existing_job:
                        existing_job["deduplicated"] = True
                        return existing_job

        job_id = str(uuid.uuid4())
        s.execute(
            "INSERT INTO jobs "
            "(id, organization_id, requested_by, kind, dataset_id, model_run_id, status, "
            "progress, payload, result, attempt_count, max_attempts, cancel_requested, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'queued', 0, ?, '{}', 0, 3, ?, ?)",
            (
                job_id,
                organization_id,
                requested_by,
                kind,
                dataset_id,
                model_run_id,
                json_dumps(payload),
                False if db.backend == "postgres" else 0,
                now_iso,
            ),
        )
        # Record the enqueue intent in the same transaction as the job. The database-polled
        # worker atomically marks this outbox row dispatched when it claims the job.
        s.execute(
            "INSERT INTO job_outbox "
            "(organization_id, job_id, event_type, status, available_at, created_at) "
            "VALUES (?, ?, 'job_enqueued', 'pending', ?, ?)",
            (organization_id, job_id, now_iso, now_iso),
        )
        if clean_key:
            s.execute(
                "DELETE FROM idempotency_keys "
                "WHERE organization_id = ? AND user_id = ? AND idempotency_key = ?",
                (organization_id, requested_by, clean_key),
            )
            s.execute(
                "INSERT INTO idempotency_keys "
                "(organization_id, user_id, idempotency_key, request_sha256, "
                "job_id, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    organization_id,
                    requested_by,
                    clean_key,
                    fingerprint,
                    job_id,
                    now_iso,
                    expires_iso,
                ),
            )
        record_audit_event(
            s,
            organization_id=organization_id,
            actor_user_id=requested_by,
            action=f"job.enqueued.{kind}",
            resource_type="job",
            resource_id=job_id,
            outcome="success",
            request_id=request_id,
            source_ip=source_ip,
            details={"dataset_id": dataset_id, "model_run_id": model_run_id},
        )
        metrics.inc("bankpropensity_jobs_enqueued_total", labels={"kind": kind})
        return {
            "id": job_id,
            "organization_id": organization_id,
            "requested_by": requested_by,
            "kind": kind,
            "dataset_id": dataset_id,
            "model_run_id": model_run_id,
            "status": "queued",
            "progress": 0,
            "created_at": now_iso,
            "deduplicated": False,
        }


def get_job(db: Database, *, organization_id: str, job_id: str) -> dict[str, Any] | None:
    with db.transaction(org_id=organization_id) as s:
        row = s.fetchone(
            "SELECT * FROM jobs WHERE organization_id = ? AND id = ?",
            (organization_id, job_id),
        )
    if not row:
        return None
    row["payload"] = json_loads(row.get("payload"), {})
    row["result"] = json_loads(row.get("result"), {})
    return row


def list_jobs(
    db: Database,
    *,
    organization_id: str,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    safe_limit = max(1, min(int(limit), 100))
    safe_offset = max(0, int(offset))
    with db.transaction(org_id=organization_id) as s:
        total = int(
            s.scalar("SELECT COUNT(*) FROM jobs WHERE organization_id = ?", (organization_id,)) or 0
        )
        rows = s.fetchall(
            "SELECT id, kind, dataset_id, model_run_id, status, progress, attempt_count, "
            "max_attempts, cancel_requested, error_code, error_message, created_at, "
            "started_at, completed_at, requested_by, result "
            "FROM jobs WHERE organization_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (organization_id, safe_limit, safe_offset),
        )
    for row in rows:
        row["result"] = json_loads(row.get("result"), {})
    return rows, total


def request_cancel_job(
    db: Database,
    *,
    organization_id: str,
    job_id: str,
    actor_user_id: str,
    allow_any: bool,
    request_id: str | None = None,
    source_ip: str | None = None,
) -> str:
    """Cancel a queued job immediately or flag a running job for cooperative stop."""
    now_iso = utcnow_iso()
    with db.transaction(org_id=organization_id, user_id=actor_user_id, immediate=True) as s:
        job = s.fetchone(
            "SELECT id, status, requested_by FROM jobs WHERE organization_id = ? AND id = ?",
            (organization_id, job_id),
        )
        if not job:
            return "not_found"
        if not allow_any and str(job["requested_by"]) != actor_user_id:
            return "forbidden"
        if job["status"] == "queued":
            s.execute(
                "UPDATE jobs SET status = 'cancelled', cancel_requested = ?, completed_at = ? "
                "WHERE organization_id = ? AND id = ?",
                (True if db.backend == "postgres" else 1, now_iso, organization_id, job_id),
            )
            outcome_state = "cancelled"
        elif job["status"] == "running":
            s.execute(
                "UPDATE jobs SET cancel_requested = ? WHERE organization_id = ? AND id = ?",
                (True if db.backend == "postgres" else 1, organization_id, job_id),
            )
            outcome_state = "cancel_requested"
        else:
            return "already_finished"
        record_audit_event(
            s,
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            action="job.cancel",
            resource_type="job",
            resource_id=job_id,
            outcome="success",
            request_id=request_id,
            source_ip=source_ip,
            details={"state": outcome_state},
        )
        return outcome_state


def reclaim_stale_jobs(db: Database, *, stale_seconds: int = STALE_HEARTBEAT_SECONDS) -> int:
    """Recover abandoned jobs, including all tenants on PostgreSQL.

    Uses a bounded definer function for the cross-tenant PostgreSQL recovery path.
    """
    safe_stale_seconds = max(1, min(int(stale_seconds), 86400))
    if db.backend == "postgres":
        with db.transaction(immediate=True) as s:
            return int(s.scalar("SELECT reclaim_stale_jobs(?)", (safe_stale_seconds,)) or 0)
    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=safe_stale_seconds)).isoformat()
    now_iso = utcnow_iso()
    reclaimed = 0
    with db.transaction(immediate=True) as s:
        stale = s.fetchall(
            "SELECT id, organization_id, attempt_count, max_attempts FROM jobs "
            "WHERE status = 'running' AND heartbeat_at IS NOT NULL AND heartbeat_at < ?",
            (cutoff,),
        )
        for job in stale:
            attempts = int(job["attempt_count"])
            max_attempts = int(job["max_attempts"])
            if attempts < max_attempts:
                s.execute(
                    "UPDATE jobs SET status = 'queued', worker_id = NULL, heartbeat_at = NULL, "
                    "error_code = 'worker_timeout', "
                    "error_message = 'Worker stopped responding; retrying.' "
                    "WHERE organization_id = ? AND id = ?",
                    (str(job["organization_id"]), str(job["id"])),
                )
                s.execute(
                    "UPDATE job_outbox SET status = 'pending', dispatched_at = NULL, "
                    "available_at = ? WHERE organization_id = ? AND job_id = ?",
                    (now_iso, str(job["organization_id"]), str(job["id"])),
                )
            else:
                s.execute(
                    "UPDATE jobs SET status = 'failed', completed_at = ?, "
                    "error_code = 'max_attempts_exceeded', "
                    "error_message = 'Job exceeded maximum retry attempts after worker failure.' "
                    "WHERE organization_id = ? AND id = ?",
                    (now_iso, str(job["organization_id"]), str(job["id"])),
                )
            reclaimed += 1
    return reclaimed


def claim_next_job(db: Database, *, worker_id: str) -> dict[str, Any] | None:
    """Atomically claim one queued job using SKIP LOCKED (Postgres) or IMMEDIATE tx (SQLite)."""
    now_iso = utcnow_iso()
    with db.transaction(immediate=True) as s:
        if db.backend == "postgres":
            row = s.fetchone("SELECT * FROM claim_next_queued_job(?)", (worker_id,))
            if not row:
                return None
            row["payload"] = json_loads(row.get("payload"), {})
            row["result"] = json_loads(row.get("result"), {})
            return row
        else:
            row = s.fetchone(
                "SELECT * FROM jobs WHERE status = 'queued' ORDER BY created_at ASC LIMIT 1"
            )
            if not row:
                return None
            org_id = str(row["organization_id"])
            job_id = str(row["id"])
            attempts = int(row["attempt_count"]) + 1
            s.execute(
                "UPDATE jobs SET status = 'running', progress = 0, attempt_count = ?, "
                "worker_id = ?, heartbeat_at = ?, started_at = COALESCE(started_at, ?), "
                "error_code = NULL, error_message = NULL "
                "WHERE organization_id = ? AND id = ? AND status = 'queued'",
                (attempts, worker_id, now_iso, now_iso, org_id, job_id),
            )
            s.execute(
                "UPDATE job_outbox SET status = 'dispatched', dispatched_at = ? "
                "WHERE organization_id = ? AND job_id = ? AND status = 'pending'",
                (now_iso, org_id, job_id),
            )
            row["status"] = "running"
            row["progress"] = 0
            row["attempt_count"] = attempts
            row["worker_id"] = worker_id
            row["error_code"] = None
            row["error_message"] = None
            row["payload"] = json_loads(row.get("payload"), {})
            row["result"] = json_loads(row.get("result"), {})
            return row


def _owned_job_row(
    session: Any,
    db: Database,
    *,
    organization_id: str,
    job_id: str,
    worker_id: str,
    attempt_count: int,
) -> dict[str, Any] | None:
    """Lock and return a job only while this exact claim generation owns the lease."""
    query = (
        "SELECT worker_id, status, cancel_requested, attempt_count FROM jobs "
        "WHERE organization_id = ? AND id = ?"
    )
    if db.backend == "postgres":
        query += " FOR UPDATE"
    row = session.fetchone(query, (organization_id, job_id))
    if (
        row is None
        or row.get("status") != "running"
        or str(row.get("worker_id") or "") != worker_id
        or int(row.get("attempt_count") or 0) != int(attempt_count)
    ):
        return None
    return row


def _discard_uncommitted_export(store: Storage, result: dict[str, Any]) -> None:
    """Remove an export staged by a worker that did not commit its terminal job state."""
    export_id = result.get("export_id")
    extension = result.get("extension")
    if not isinstance(export_id, str) or extension not in {".csv", ".pdf", ".xlsx"}:
        return
    try:
        store.delete_export_file(validate_id(export_id), str(extension))
    except Exception:
        logger.exception("Could not remove an uncommitted export artifact.")


def _update_job_progress(
    db: Database,
    *,
    organization_id: str,
    job_id: str,
    worker_id: str,
    attempt_count: int,
    progress: int,
) -> None:
    with db.transaction(org_id=organization_id, immediate=True) as s:
        owned = _owned_job_row(
            s,
            db,
            organization_id=organization_id,
            job_id=job_id,
            worker_id=worker_id,
            attempt_count=attempt_count,
        )
        if owned is None:
            raise JobLeaseLostError("This worker no longer owns the job lease.")
        if owned.get("cancel_requested"):
            raise JobCancelledError("Job cancellation was requested by the user.")
        cursor = s.execute(
            "UPDATE jobs SET progress = ?, heartbeat_at = ? "
            "WHERE organization_id = ? AND id = ? AND worker_id = ? "
            "AND attempt_count = ? AND status = 'running'",
            (
                max(0, min(100, int(progress))),
                utcnow_iso(),
                organization_id,
                job_id,
                worker_id,
                attempt_count,
            ),
        )
        if cursor.rowcount != 1:
            raise JobLeaseLostError("This worker no longer owns the job lease.")


def _safe_job_error_message(error: Exception) -> str:
    """Expose only bounded dataset-parser validation messages to tenant users."""
    if isinstance(error, DatasetReadError):
        return str(error)[:400]
    # In particular, FileNotFoundError and arbitrary ValueError/RuntimeError strings
    # may contain absolute paths, host details, or other internal deployment metadata.
    return "Job could not be completed due to an internal error."


def _execute_job_inner(
    db: Database,
    store: Storage,
    job: dict[str, Any],
) -> dict[str, Any]:
    """Execute one claimed background job safely inside its tenant context."""
    job_id = str(job["id"])
    org_id = str(job["organization_id"])
    requested_by = str(job["requested_by"])
    kind = str(job["kind"])
    payload = job.get("payload") or {}
    worker_id = str(job.get("worker_id") or "")
    attempt_count = int(job.get("attempt_count") or 0)
    started = time.perf_counter()
    result: dict[str, Any] = {}

    try:
        with db.transaction(org_id=org_id, immediate=True) as lease_session:
            owned = _owned_job_row(
                lease_session,
                db,
                organization_id=org_id,
                job_id=job_id,
                worker_id=worker_id,
                attempt_count=attempt_count,
            )
            if owned is None:
                raise JobLeaseLostError("This worker no longer owns the job lease.")
            if owned.get("cancel_requested"):
                raise JobCancelledError("Job cancellation was requested by the user.")

        # A prior attempt may have committed the trained model and linked it to this
        # job before losing its final acknowledgement. Resume from that checkpoint
        # rather than training and publishing a second model.
        if kind == "train" and job.get("model_run_id"):
            resumed_model_id = str(job["model_run_id"])
            with db.transaction(org_id=org_id, immediate=True) as s:
                owned = _owned_job_row(
                    s,
                    db,
                    organization_id=org_id,
                    job_id=job_id,
                    worker_id=worker_id,
                    attempt_count=attempt_count,
                )
                if owned is None:
                    raise JobLeaseLostError("This worker no longer owns the job lease.")
                existing_model = s.fetchone(
                    "SELECT id, champion_name, metadata FROM model_runs "
                    "WHERE organization_id = ? AND id = ? AND status = 'succeeded'",
                    (org_id, resumed_model_id),
                )
            if existing_model is None:
                raise RuntimeError("The job's committed model checkpoint is missing.")
            existing_metadata = json_loads(existing_model.get("metadata"), {})
            if not isinstance(existing_metadata, dict):
                existing_metadata = {}
            result = {
                "model_run_id": resumed_model_id,
                "champion_name": str(existing_model.get("champion_name") or ""),
                "target_rows_used": int(
                    existing_metadata.get("target_rows_used", existing_metadata.get("rows", 0))
                    or 0
                ),
                "target_rows_dropped": int(existing_metadata.get("target_rows_dropped", 0) or 0),
            }

        if kind == "train" and result:
            pass
        elif kind == "train":
            dataset_id = str(job["dataset_id"])
            with db.transaction(org_id=org_id) as s:
                ds = s.fetchone(
                    "SELECT id, filename, deleted_at FROM datasets "
                    "WHERE organization_id = ? AND id = ?",
                    (org_id, dataset_id),
                )
            if not ds or ds.get("deleted_at"):
                raise FileNotFoundError("Dataset was not found for this organization.")
            frame = store.load_dataset(dataset_id)
            bundle = train_models(
                frame,
                target_column=str(payload["target_column"]),
                positive_label=str(payload.get("positive_label") or ""),
                task_type=str(payload.get("task_type", "binary_classification")),
                test_size=float(payload.get("test_size", 0.2)),
                scratch_epochs=int(payload.get("scratch_epochs", 200)),
                rf_estimators=int(payload.get("rf_estimators", 25)),
                exclude_columns=list(payload.get("exclude_columns") or []),
                include_columns=(
                    list(payload.get("include_columns") or [])
                    if payload.get("include_columns") is not None
                    else None
                ),
                split_strategy=str(payload.get("split_strategy", "random")),
                time_column=payload.get("time_column"),
                group_column=payload.get("group_column"),
                threshold_objective=str(payload.get("threshold_objective", "f1")),
                false_positive_cost=float(payload.get("false_positive_cost", 1.0)),
                false_negative_cost=float(payload.get("false_negative_cost", 5.0)),
                subgroup_column=payload.get("subgroup_column"),
                progress_callback=lambda pct: _update_job_progress(
                    db,
                    organization_id=org_id,
                    job_id=job_id,
                    worker_id=worker_id,
                    attempt_count=attempt_count,
                    progress=pct,
                ),
            )
            run_id = new_id()
            bundle["lineage"] = {
                "model_run_id": run_id, "source_dataset_id": dataset_id,
                "training_job_id": job_id, "parent_model_run_id": None,
                "dataset_fingerprint_sha256": (
                    bundle.get("dataset_fingerprint") or {}
                ).get("sha256"),
            }
            bundle["model_card"] = build_model_card(
                bundle, {"model_run_id": run_id, "dataset_id": dataset_id,
                         "filename": str(ds["filename"])}
            )
            metadata = {
                "created_at": bundle["created_at"],
                "dataset_id": dataset_id,
                "organization_id": org_id,
                "filename": str(ds["filename"]),
                "target_column": str(payload["target_column"]),
                "task_type": str(bundle.get("task_type", "binary_classification")),
                "positive_label": str(payload.get("positive_label") or ""),
                "champion_name": bundle["champion_name"],
                "test_metrics": bundle["test_metrics"],
                "validation_metrics": bundle["validation_metrics"],
                "rows": bundle["row_count"],
                "target_rows_used": bundle.get("target_rows_used", bundle["row_count"]),
                "target_rows_dropped": bundle.get("target_rows_dropped", 0),
                "training_sample": bundle.get("training_sample", {}),
                "date_parse_diagnostics": bundle.get("date_parse_diagnostics", []),
                "dataset_fingerprint": bundle.get("dataset_fingerprint", {}),
                "reproducibility": bundle.get("reproducibility", {}),
                "lineage": bundle.get("lineage", {}),
                "model_card": bundle.get("model_card", {}),
                "schema_version": 2,
            }
            manifest = store.save_model(run_id, bundle, metadata, organization_id=org_id)
            artifact_sha = manifest["sha256"] if manifest else None
            try:
                with db.transaction(org_id=org_id, user_id=requested_by, immediate=True) as s:
                    owned = _owned_job_row(
                        s,
                        db,
                        organization_id=org_id,
                        job_id=job_id,
                        worker_id=worker_id,
                        attempt_count=attempt_count,
                    )
                    if owned is None:
                        raise JobLeaseLostError("This worker no longer owns the job lease.")
                    if owned.get("cancel_requested"):
                        raise JobCancelledError("Job cancellation was requested by the user.")
                    s.execute(
                        "INSERT INTO model_runs "
                        "(id, organization_id, dataset_id, created_by, "
                        "champion_name, target_column, "
                        "positive_label, object_key, artifact_sha256, metadata, "
                        "metadata_schema_version, status, created_at, completed_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 2, 'succeeded', ?, ?)",
                        (
                            run_id,
                            org_id,
                            dataset_id,
                            requested_by,
                            bundle["champion_name"],
                            str(payload["target_column"]),
                            str(payload.get("positive_label") or ""),
                            f"models/{run_id}/model.joblib",
                            artifact_sha,
                            json_dumps(metadata),
                            bundle["created_at"],
                            utcnow_iso(),
                        ),
                    )
                    record_audit_event(
                        s,
                        organization_id=org_id,
                        actor_user_id=requested_by,
                        action="model.trained",
                        resource_type="model_run",
                        resource_id=run_id,
                        outcome="success",
                        details={
                            "dataset_id": dataset_id,
                            "job_id": job_id,
                            "champion_name": bundle["champion_name"],
                        },
                    )
                    linked = s.execute(
                        "UPDATE jobs SET model_run_id = ?, heartbeat_at = ? "
                        "WHERE organization_id = ? AND id = ? "
                        "AND worker_id = ? AND attempt_count = ? AND status = 'running'",
                        (run_id, utcnow_iso(), org_id, job_id, worker_id, attempt_count),
                    )
                    if linked.rowcount != 1:
                        raise JobLeaseLostError("This worker no longer owns the job lease.")
            except Exception:
                # A lost connection may obscure whether COMMIT reached PostgreSQL.
                # Remove files only after a successful query proves no DB row exists.
                try:
                    with db.transaction(org_id=org_id) as check:
                        committed = check.fetchone(
                            "SELECT id FROM model_runs WHERE organization_id = ? AND id = ?",
                            (org_id, run_id),
                        )
                    if not committed:
                        store.delete_model_files(run_id)
                except Exception:
                    logger.exception(
                        "Could not determine model commit state; preserving artifact run_id=%s",
                        run_id,
                    )
                raise
            result = {
                "model_run_id": run_id,
                "champion_name": bundle["champion_name"],
                "target_rows_used": bundle.get("target_rows_used", bundle["row_count"]),
                "target_rows_dropped": bundle.get("target_rows_dropped", 0),
            }
            metrics.observe(
                "bankpropensity_training_duration_seconds", time.perf_counter() - started
            )

        elif kind == "batch_score":
            run_id = str(job["model_run_id"])
            input_path = Path(str(payload["input_path"]))
            display_name = str(payload.get("filename", "batch.csv"))
            _update_job_progress(
                db,
                organization_id=org_id,
                job_id=job_id,
                worker_id=worker_id,
                attempt_count=attempt_count,
                progress=15,
            )
            bundle = store.load_model(run_id, organization_id=org_id, require_signature=True)
            frame = read_dataset(
                io.BytesIO(store.read_secure_file(input_path, migrate_legacy=True)),
                display_name,
            )
            _update_job_progress(
                db,
                organization_id=org_id,
                job_id=job_id,
                worker_id=worker_id,
                attempt_count=attempt_count,
                progress=55,
            )
            scored = score_frame(
                bundle,
                frame,
                progress_callback=lambda percent: _update_job_progress(
                    db,
                    organization_id=org_id,
                    job_id=job_id,
                    worker_id=worker_id,
                    attempt_count=attempt_count,
                    progress=min(90, 55 + int(percent * 0.35)),
                ),
            )
            export_id = new_id()
            store.save_export(export_id, ".csv", csv_bytes(scored))
            # Keep the staged input until the job's terminal state is committed.
            # A worker crash before commit must be retryable from the same input.
            result = {
                "export_id": export_id,
                "extension": ".csv",
                "download_name": f"bankpropensity_scores_{run_id[:8]}.csv",
                "rows_scored": int(len(scored)),
                "missing_input_columns": list(
                    scored.attrs.get("missing_input_columns") or []
                ),
            }

        elif kind == "unsupervised_analysis":
            dataset_id = str(job.get("dataset_id") or "")
            with db.transaction(org_id=org_id) as s:
                ds = s.fetchone(
                    "SELECT id, filename, deleted_at FROM datasets "
                    "WHERE organization_id = ? AND id = ?",
                    (org_id, dataset_id),
                )
            if not ds or ds.get("deleted_at"):
                raise FileNotFoundError("Dataset was not found for this organization.")
            frame = store.load_dataset(dataset_id)
            dataset_metadata = store.dataset_metadata(dataset_id)
            _update_job_progress(
                db,
                organization_id=org_id,
                job_id=job_id,
                worker_id=worker_id,
                attempt_count=attempt_count,
                progress=10,
            )
            analysis_summary, workbook_bytes = run_unsupervised_analysis(
                frame,
                method=str(payload.get("method", "")),
                cluster_count=payload.get("cluster_count"),
                contamination=float(payload.get("contamination", 0.05)),
                dataset_profile=dataset_metadata.get("profile"),
                progress_callback=lambda percent: _update_job_progress(
                    db,
                    organization_id=org_id,
                    job_id=job_id,
                    worker_id=worker_id,
                    attempt_count=attempt_count,
                    progress=min(95, 10 + int(percent * 0.85)),
                ),
            )
            export_id = new_id()
            store.save_export(export_id, ".xlsx", workbook_bytes)
            method_label = str(analysis_summary["method_label"])
            result = {
                "export_id": export_id,
                "extension": ".xlsx",
                "download_name": (
                    f"bankpropensity_{analysis_summary['method']}_{job_id[:8]}.xlsx"
                ),
                "analysis_method": str(analysis_summary["method"]),
                "method_label": method_label,
                "rows_analyzed": int(analysis_summary["rows_analyzed"]),
                "feature_count": int(analysis_summary["feature_count"]),
                "features_excluded": int(analysis_summary["excluded_feature_count"]),
                "excluded_features": list(analysis_summary.get("features_excluded") or []),
                "features_used": list(analysis_summary["features_used"]),
                "cluster_count": analysis_summary.get("cluster_count"),
                "silhouette_score": analysis_summary.get("silhouette_score"),
                "cluster_stability": analysis_summary.get("cluster_stability"),
                "anomaly_count": analysis_summary.get("anomaly_count"),
                "anomaly_pct": analysis_summary.get("anomaly_pct"),
                "baseline_comparison": analysis_summary.get("baseline_comparison"),
                "lof_comparison": analysis_summary.get("lof_comparison"),
            }

        elif kind == "time_series_forecast":
            dataset_id = str(job.get("dataset_id") or "")
            with db.transaction(org_id=org_id) as s:
                ds = s.fetchone(
                    "SELECT id, filename, deleted_at FROM datasets "
                    "WHERE organization_id = ? AND id = ?",
                    (org_id, dataset_id),
                )
            if not ds or ds.get("deleted_at"):
                raise FileNotFoundError("Dataset was not found for this organization.")
            frame = store.load_dataset(dataset_id)
            _update_job_progress(
                db,
                organization_id=org_id,
                job_id=job_id,
                worker_id=worker_id,
                attempt_count=attempt_count,
                progress=10,
            )
            forecast_summary, workbook_bytes = run_time_series_forecast(
                frame,
                date_column=str(payload.get("date_column", "")),
                target_column=str(payload.get("target_column", "")),
                frequency=str(payload.get("frequency", "M")),
                aggregation=str(payload.get("aggregation", "sum")),
                horizon=int(payload.get("horizon", 12)),
                progress_callback=lambda percent: _update_job_progress(
                    db,
                    organization_id=org_id,
                    job_id=job_id,
                    worker_id=worker_id,
                    attempt_count=attempt_count,
                    progress=min(95, 10 + int(percent * 0.85)),
                ),
            )
            export_id = new_id()
            store.save_export(export_id, ".xlsx", workbook_bytes)
            result = {
                "export_id": export_id,
                "extension": ".xlsx",
                "download_name": f"bankpropensity_forecast_{job_id[:8]}.xlsx",
                "forecast_method": forecast_summary["selected_method"],
                "date_column": forecast_summary["date_column"],
                "target_column": forecast_summary["target_column"],
                "frequency": forecast_summary["frequency"],
                "frequency_label": forecast_summary["frequency_label"],
                "aggregation": forecast_summary["aggregation"],
                "horizon": forecast_summary["horizon"],
                "observed_periods": forecast_summary["observed_periods"],
                "imputed_periods": forecast_summary["imputed_periods"],
                "invalid_date_rows": forecast_summary["invalid_date_rows"],
                "invalid_target_rows": forecast_summary["invalid_target_rows"],
                "backtest_folds": forecast_summary["backtest_folds"],
                "backtest_points": forecast_summary["backtest_points"],
                "mae": forecast_summary["mae"],
                "rmse": forecast_summary["rmse"],
                "smape_pct": forecast_summary["smape_pct"],
                "baseline_mae": forecast_summary["baseline_mae"],
                "interval_method": forecast_summary["interval_method"],
            }

        elif kind == "report_pdf":
            run_id = str(job["model_run_id"])
            _update_job_progress(
                db,
                organization_id=org_id,
                job_id=job_id,
                worker_id=worker_id,
                attempt_count=attempt_count,
                progress=20,
            )
            bundle = store.load_model(run_id, organization_id=org_id, require_signature=True)
            metadata = store.model_metadata(run_id)
            data = build_decision_report(metadata, bundle)
            export_id = new_id()
            store.save_export(export_id, ".pdf", data)
            result = {
                "export_id": export_id,
                "extension": ".pdf",
                "download_name": f"bankpropensity_report_{run_id[:8]}.pdf",
            }

        elif kind == "metrics_xlsx":
            run_id = str(job["model_run_id"])
            _update_job_progress(
                db,
                organization_id=org_id,
                job_id=job_id,
                worker_id=worker_id,
                attempt_count=attempt_count,
                progress=20,
            )
            bundle = store.load_model(run_id, organization_id=org_id, require_signature=True)
            metadata = store.model_metadata(run_id)
            data = metrics_xlsx_bytes(bundle, metadata)
            export_id = new_id()
            store.save_export(export_id, ".xlsx", data)
            result = {
                "export_id": export_id,
                "extension": ".xlsx",
                "download_name": f"bankpropensity_metrics_{run_id[:8]}.xlsx",
            }

        with db.transaction(org_id=org_id, immediate=True) as s:
            owned = _owned_job_row(
                s,
                db,
                organization_id=org_id,
                job_id=job_id,
                worker_id=worker_id,
                attempt_count=attempt_count,
            )
            if owned is None:
                raise JobLeaseLostError("This worker no longer owns the job lease.")
            if owned.get("cancel_requested"):
                raise JobCancelledError("Job cancellation was requested by the user.")
            completed_at = utcnow_iso()
            finished = s.execute(
                "UPDATE jobs SET status = 'succeeded', progress = 100, result = ?, "
                "completed_at = ?, heartbeat_at = ? WHERE organization_id = ? AND id = ? "
                "AND worker_id = ? AND attempt_count = ? AND status = 'running'",
                (
                    json_dumps(result),
                    completed_at,
                    completed_at,
                    org_id,
                    job_id,
                    worker_id,
                    attempt_count,
                ),
            )
            if finished.rowcount != 1:
                raise JobLeaseLostError("This worker no longer owns the job lease.")
            record_audit_event(
                s,
                organization_id=org_id,
                actor_user_id=requested_by,
                action=f"job.succeeded.{kind}",
                resource_type="job",
                resource_id=job_id,
                outcome="success",
                details={"duration_ms": round((time.perf_counter() - started) * 1000, 1)},
            )
        metrics.inc(
            "bankpropensity_jobs_completed_total", labels={"kind": kind, "status": "succeeded"}
        )
        metrics.observe(
            "bankpropensity_job_duration_seconds",
            time.perf_counter() - started,
            labels={"kind": kind},
        )
        if kind == "batch_score":
            _cleanup_staged_batch_input(store, payload)
        return {"status": "succeeded", "result": result}

    except JobLeaseLostError:
        logger.warning(
            "Discarding work from a worker that lost its job lease "
            "job_id=%s org_id=%s worker_id=%s",
            job_id,
            org_id,
            worker_id,
        )
        _discard_uncommitted_export(store, result)
        return {"status": "lease_lost"}

    except JobCancelledError:
        with db.transaction(org_id=org_id, immediate=True) as s:
            owned = _owned_job_row(
                s,
                db,
                organization_id=org_id,
                job_id=job_id,
                worker_id=worker_id,
                attempt_count=attempt_count,
            )
            if owned is None:
                _discard_uncommitted_export(store, result)
                return {"status": "lease_lost"}
            cancelled = s.execute(
                "UPDATE jobs SET status = 'cancelled', completed_at = ?, error_code = 'cancelled', "
                "error_message = 'Cancelled by user request.' "
                "WHERE organization_id = ? AND id = ? AND worker_id = ? "
                "AND attempt_count = ? AND status = 'running'",
                (utcnow_iso(), org_id, job_id, worker_id, attempt_count),
            )
            if cancelled.rowcount != 1:
                _discard_uncommitted_export(store, result)
                return {"status": "lease_lost"}
        _discard_uncommitted_export(store, result)
        if kind == "batch_score":
            _cleanup_staged_batch_input(store, payload)
        metrics.inc(
            "bankpropensity_jobs_completed_total", labels={"kind": kind, "status": "cancelled"}
        )
        return {"status": "cancelled"}

    except Exception as exc:
        logger.exception(
            "Background job failed job_id=%s kind=%s org_id=%s",
            job_id,
            kind,
            org_id,
            extra={"job_id": job_id, "org_id": org_id},
        )
        error_code = exc.__class__.__name__[:80]
        safe_message = _safe_job_error_message(exc)
        with db.transaction(org_id=org_id, immediate=True) as s:
            owned = _owned_job_row(
                s,
                db,
                organization_id=org_id,
                job_id=job_id,
                worker_id=worker_id,
                attempt_count=attempt_count,
            )
            if owned is None:
                _discard_uncommitted_export(store, result)
                return {"status": "lease_lost"}
            failed = s.execute(
                "UPDATE jobs SET status = 'failed', completed_at = ?, error_code = ?, "
                "error_message = ? WHERE organization_id = ? AND id = ? "
                "AND worker_id = ? AND attempt_count = ? AND status = 'running'",
                (utcnow_iso(), error_code, safe_message, org_id, job_id, worker_id, attempt_count),
            )
            if failed.rowcount != 1:
                _discard_uncommitted_export(store, result)
                return {"status": "lease_lost"}
            record_audit_event(
                s,
                organization_id=org_id,
                actor_user_id=requested_by,
                action=f"job.failed.{kind}",
                resource_type="job",
                resource_id=job_id,
                outcome="failure",
                details={"error_code": error_code},
            )
        _discard_uncommitted_export(store, result)
        if kind == "batch_score":
            _cleanup_staged_batch_input(store, payload)
        metrics.inc(
            "bankpropensity_jobs_completed_total", labels={"kind": kind, "status": "failed"}
        )
        return {"status": "failed", "error_code": error_code, "error_message": safe_message}


GUEST_WORKSPACE_RETENTION_HOURS = 24


def cleanup_expired_guest_workspaces(
    db: Database,
    store: Storage,
    *,
    retention_hours: int = GUEST_WORKSPACE_RETENTION_HOURS,
    now: datetime | None = None,
) -> int:
    """Erase expired demo guest data while retaining minimal append-only audit history.

    Guest session cookies expire well before this retention window. Workspaces with
    queued/running jobs are skipped so cleanup never races active work.
    """
    if db.backend != "sqlite":
        return 0

    safe_hours = max(1, min(int(retention_hours), 168))
    current = now or datetime.now(timezone.utc)
    cutoff = (current - timedelta(hours=safe_hours)).isoformat()
    cutoff_epoch = (current - timedelta(hours=safe_hours)).timestamp()
    with db.transaction() as session:
        organizations = session.fetchall(
            "SELECT o.id FROM organizations o "
            "WHERE o.slug LIKE 'guest-%' "
            "AND COALESCE(o.last_activity_at, o.created_at) < ? "
            "AND NOT EXISTS ("
            "SELECT 1 FROM audit_events a WHERE a.organization_id = o.id "
            "AND a.action = 'workspace.guest_expired'"
            ") ORDER BY COALESCE(o.last_activity_at, o.created_at) LIMIT 500",
            (cutoff,),
        )

    expired_count = 0
    for organization in organizations:
        org_id = str(organization["id"])
        with db.transaction(org_id=org_id, immediate=True) as session:
            # Recheck activity under the SQLite write lock. If a browser request
            # refreshed the timestamp first, this workspace is not expired.
            still_expired = session.fetchone(
                "SELECT id FROM organizations WHERE id = ? AND slug LIKE 'guest-%' "
                "AND COALESCE(last_activity_at, created_at) < ? "
                "AND NOT EXISTS ("
                "SELECT 1 FROM audit_events a WHERE a.organization_id = organizations.id "
                "AND a.action = 'workspace.guest_expired'"
                ")",
                (org_id, cutoff),
            )
            if still_expired is None:
                continue
            # Stop queued guest analyses before deleting their source datasets.
            # A running worker must finish before files are removed; queued work can
            # safely be failed so it cannot start against an expired workspace.
            session.execute(
                "UPDATE jobs SET status = 'failed', "
                "error_code = 'WORKSPACE_EXPIRED', "
                "error_message = 'Guest workspace expired before queued analysis began.' "
                "WHERE organization_id = ? AND status = 'queued'",
                (org_id,),
            )
            active_jobs = int(
                session.scalar(
                    "SELECT COUNT(*) FROM jobs WHERE organization_id = ? "
                    "AND status = 'running'",
                    (org_id,),
                ) or 0
            )
            if active_jobs:
                continue
            # Disable the stale guest identity before deleting files. A concurrent
            # request must refresh activity before it can use this workspace.
            session.execute(
                "UPDATE organizations SET disabled_at = COALESCE(disabled_at, ?) WHERE id = ?",
                (current.isoformat(), org_id),
            )
            datasets = session.fetchall(
                "SELECT id FROM datasets WHERE organization_id = ?",
                (org_id,),
            )
            models = session.fetchall(
                "SELECT id FROM model_runs WHERE organization_id = ?",
                (org_id,),
            )
            job_rows = session.fetchall(
                "SELECT payload, result FROM jobs WHERE organization_id = ?",
                (org_id,),
            )

        export_refs: set[tuple[str, str]] = set()
        batch_payloads: list[dict[str, Any]] = []
        for job_row in job_rows:
            result = json_loads(job_row.get("result"), {})
            if isinstance(result, dict):
                export_id = result.get("export_id")
                extension = result.get("extension")
                if isinstance(export_id, str) and extension in {".csv", ".pdf", ".xlsx"}:
                    try:
                        export_refs.add((validate_id(export_id), str(extension)))
                    except ValueError:
                        logger.warning("Ignoring invalid export reference during guest cleanup.")
            payload = json_loads(job_row.get("payload"), {})
            if isinstance(payload, dict) and payload.get("input_path"):
                batch_payloads.append(payload)

        try:
            for dataset in datasets:
                store.delete_dataset_files(str(dataset["id"]))
            for model in models:
                store.delete_model_files(str(model["id"]))
            for export_id, extension in export_refs:
                store.delete_export_file(export_id, extension)
            for payload in batch_payloads:
                _cleanup_staged_batch_input(store, payload)
        except Exception:
            logger.exception(
                "Guest workspace file cleanup failed; retaining metadata for retry org_id=%s",
                org_id,
            )
            continue

        timestamp = current.isoformat()
        try:
            with db.transaction(org_id=org_id, immediate=True) as session:
                session.execute(
                    "UPDATE model_runs SET status = 'deleted', "
                    "deleted_at = COALESCE(deleted_at, ?) "
                    "WHERE organization_id = ? AND status <> 'deleted'",
                    (timestamp, org_id),
                )
                session.execute(
                    "UPDATE datasets SET status = 'deleted', "
                    "deleted_at = COALESCE(deleted_at, ?) "
                    "WHERE organization_id = ? AND status <> 'deleted'",
                    (timestamp, org_id),
                )
                session.execute(
                    "UPDATE jobs SET payload = '{}', result = '{}', "
                    "error_message = NULL, error_code = NULL "
                    "WHERE organization_id = ?",
                    (org_id,),
                )
                session.execute(
                    "DELETE FROM idempotency_keys WHERE organization_id = ?",
                    (org_id,),
                )
                record_audit_event(
                    session,
                    organization_id=org_id,
                    actor_user_id=None,
                    action="workspace.guest_expired",
                    resource_type="workspace",
                    resource_id=org_id,
                    outcome="success",
                    details={
                        "datasets_removed": len(datasets),
                        "models_removed": len(models),
                        "exports_removed": len(export_refs),
                        "retention_hours": safe_hours,
                    },
                )
                session.execute(
                    "UPDATE organizations SET disabled_at = ? WHERE id = ?",
                    (timestamp, org_id),
                )
            expired_count += 1
        except Exception:
            logger.exception(
                "Guest workspace cleanup transaction failed; workspace remains retryable "
                "org_id=%s",
                org_id,
            )

    # Remove abandoned application-generated staging files which never reached a job row.
    staging_root = store.root / "batch_inputs"
    try:
        if staging_root.exists() and not staging_root.is_symlink() and staging_root.is_dir():
            for candidate in staging_root.iterdir():
                if (
                    candidate.is_file()
                    and not candidate.is_symlink()
                    and re.fullmatch(r"[a-f0-9]{32}\.(csv|xlsx)", candidate.name)
                ):
                    try:
                        if candidate.stat().st_mtime <= cutoff_epoch:
                            candidate.unlink(missing_ok=True)
                    except OSError:
                        logger.warning("Could not remove abandoned batch staging file.")
    except OSError:
        logger.exception("Could not inspect batch staging directory during guest cleanup.")

    return expired_count


def _cleanup_staged_batch_input(store: Storage, payload: dict[str, Any]) -> None:
    """Delete only an application-generated staged batch file under DATA_ROOT."""
    raw_path = payload.get("input_path")
    if not isinstance(raw_path, str) or not raw_path:
        return
    candidate = Path(raw_path)
    allowed_root = store.root / "batch_inputs"
    try:
        if allowed_root.is_symlink() or candidate.is_symlink():
            logger.error("Refusing to remove symlinked staged batch input.")
            return
        resolved_root = allowed_root.resolve()
        resolved_candidate = candidate.resolve()
        if resolved_candidate.parent != resolved_root:
            logger.error("Refusing to remove staged input outside batch_inputs.")
            return
        if not re.fullmatch(r"[a-f0-9]{32}\.(csv|xlsx)", resolved_candidate.name):
            logger.error("Refusing to remove staged input with unexpected name.")
            return
        resolved_candidate.unlink(missing_ok=True)
    except OSError:
        logger.exception("Could not remove staged batch input.")


def _heartbeat_loop(
    db: Database,
    *,
    organization_id: str,
    job_id: str,
    worker_id: str,
    attempt_count: int,
    stop_event: threading.Event,
) -> None:
    while not stop_event.wait(HEARTBEAT_INTERVAL_SECONDS):
        try:
            with db.transaction(org_id=organization_id, immediate=True) as s:
                s.execute(
                    "UPDATE jobs SET heartbeat_at = ? "
                    "WHERE organization_id = ? AND id = ? AND worker_id = ? "
                    "AND attempt_count = ? AND status = 'running'",
                    (utcnow_iso(), organization_id, job_id, worker_id, attempt_count),
                )
            write_worker_heartbeat()
        except Exception:
            logger.exception(
                "Background job heartbeat update failed job_id=%s org_id=%s",
                job_id,
                organization_id,
            )


def execute_job(db: Database, store: Storage, job: dict[str, Any]) -> dict[str, Any]:
    """Execute a job while a side thread maintains its lease during long model fits."""
    stop_event = threading.Event()
    org_id = str(job.get("organization_id", ""))
    job_id = str(job.get("id", ""))
    worker_id = str(job.get("worker_id", ""))
    attempt_count = int(job.get("attempt_count") or 0)
    heartbeat = threading.Thread(
        target=_heartbeat_loop,
        kwargs={
            "db": db,
            "organization_id": org_id,
            "job_id": job_id,
            "worker_id": worker_id,
            "attempt_count": attempt_count,
            "stop_event": stop_event,
        },
        name=f"bp-heartbeat-{job_id[:8]}",
        daemon=True,
    )
    heartbeat.start()
    try:
        return _execute_job_inner(db, store, job)
    finally:
        stop_event.set()
        heartbeat.join(timeout=2.0)


def purge_expired_idempotency_keys(db: Database) -> int:
    now_iso = utcnow_iso()
    with db.transaction(immediate=True) as s:
        if db.backend == "postgres":
            return int(s.scalar("SELECT purge_expired_idempotency_keys(1000)") or 0)
        cursor = s.execute("DELETE FROM idempotency_keys WHERE expires_at <= ?", (now_iso,))
        return int(cursor.rowcount or 0)
