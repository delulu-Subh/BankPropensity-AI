"""Scheduled, tenant-scoped drift and delayed-outcome monitoring.

Run one invocation per organization from a scheduler. The web-runtime DSN keeps
PostgreSQL RLS active; this command intentionally cannot enumerate other tenants.
"""
from __future__ import annotations

import argparse
import json
import os
import uuid
from pathlib import Path
from typing import Any

from bankpropensity.artifacts import resolve_signing_key
from bankpropensity.auth import record_audit_event
from bankpropensity.db import Database, json_dumps, utcnow_iso, validate_postgres_monitor_role
from bankpropensity.modeling.governance import dataset_fingerprint
from bankpropensity.modeling.monitoring import analyze_model_drift
from bankpropensity.storage import create_storage

MAX_MONITOR_PAIRS = 500
ALERT_STATUSES = {"moderate_drift_signal", "high_drift_signal"}


def run_scheduled_drift_monitor(
    db: Database,
    store: Any,
    *,
    organization_id: str,
    max_pairs: int = 250,
) -> dict[str, Any]:
    """Scan newly uploaded tenant datasets against currently promoted model versions.

    A pair is rechecked only when its logical dataset fingerprint changes. This lets
    an outcome-enriched replacement of the same dataset id be evaluated later, while
    avoiding repeated identical scans. New dataset ids are always independent pairs.
    """
    if not 1 <= int(max_pairs) <= MAX_MONITOR_PAIRS:
        raise ValueError(f"max_pairs must be between 1 and {MAX_MONITOR_PAIRS}.")
    try:
        organization_id = str(uuid.UUID(str(organization_id)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("A valid organization UUID is required.") from exc

    with db.transaction(org_id=organization_id) as session:
        production_models = session.fetchall(
            "SELECT r.id AS registry_id, r.model_run_id, r.version, r.promoted_at, "
            "m.dataset_id AS training_dataset_id "
            "FROM model_registry_versions r "
            "JOIN model_runs m ON m.organization_id = r.organization_id "
            "AND m.id = r.model_run_id "
            "WHERE r.organization_id = ? AND r.lifecycle_state = 'production' "
            "AND m.status = 'succeeded' AND m.deleted_at IS NULL "
            "ORDER BY r.promoted_at ASC, r.model_run_id ASC",
            (organization_id,),
        )

    processed = 0
    skipped_unchanged = 0
    alert_count = 0
    failures: list[dict[str, str]] = []
    alerts: list[dict[str, Any]] = []

    for production in production_models:
        if processed >= max_pairs:
            break
        model_run_id = str(production["model_run_id"])
        try:
            bundle = store.load_model(
                model_run_id,
                organization_id=organization_id,
                require_signature=True,
            )
        except Exception as exc:
            failures.append({
                "model_run_id": model_run_id,
                "error": f"Model artifact could not be verified or loaded ({type(exc).__name__}).",
            })
            continue

        with db.transaction(org_id=organization_id) as session:
            datasets = session.fetchall(
                "SELECT id, filename, created_at, sha256 FROM datasets "
                "WHERE organization_id = ? AND status = 'ready' AND deleted_at IS NULL "
                "AND id <> ? AND created_at > ? "
                "ORDER BY created_at ASC, id ASC LIMIT ?",
                (
                    organization_id,
                    str(production["training_dataset_id"]),
                    production["promoted_at"],
                    max_pairs - processed,
                ),
            )

        for dataset in datasets:
            dataset_id = str(dataset["id"])
            if processed >= max_pairs:
                break
            try:
                frame = store.load_dataset(dataset_id)
                source_fingerprint = dataset_fingerprint(frame)["sha256"]
                with db.transaction(org_id=organization_id) as session:
                    previous = session.fetchone(
                        "SELECT source_fingerprint FROM model_drift_monitor_runs "
                        "WHERE organization_id = ? AND model_run_id = ? AND dataset_id = ?",
                        (organization_id, model_run_id, dataset_id),
                    )
                if previous and str(previous["source_fingerprint"]) == source_fingerprint:
                    skipped_unchanged += 1
                    continue

                report = analyze_model_drift(bundle, frame)
                report["comparison_dataset"] = {
                    "dataset_id": dataset_id,
                    "filename": str(dataset.get("filename") or "Dataset")[:255],
                    "rows": int(len(frame)),
                    "columns": int(len(frame.columns)),
                    "source_fingerprint_sha256": source_fingerprint,
                }
                report_json = json_dumps(report)
                if len(report_json.encode("utf-8")) > 2_097_152:
                    raise ValueError("Drift report exceeded the 2 MiB persistence limit.")
                drift_status = str(report.get("drift", {}).get("status", "insufficient_reference"))
                if drift_status not in {
                    "low_drift_signal",
                    "moderate_drift_signal",
                    "high_drift_signal",
                    "insufficient_reference",
                }:
                    raise ValueError("Drift analyzer returned an unsupported status.")
                labels_available = bool(
                    report.get("performance", {}).get("labels_available", False)
                )
                now = utcnow_iso()
                with db.transaction(
                    org_id=organization_id,
                    immediate=True,
                ) as session:
                    session.execute(
                        "INSERT INTO model_drift_monitor_runs "
                        "(id, organization_id, registry_id, model_run_id, dataset_id, "
                        "registry_version, source_fingerprint, drift_status, labels_available, "
                        "report_json, check_count, created_at, last_checked_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?) "
                        "ON CONFLICT(organization_id, model_run_id, dataset_id) DO UPDATE SET "
                        "registry_id = excluded.registry_id, "
                        "registry_version = excluded.registry_version, "
                        "source_fingerprint = excluded.source_fingerprint, "
                        "drift_status = excluded.drift_status, "
                        "labels_available = excluded.labels_available, "
                        "report_json = excluded.report_json, "
                        "check_count = model_drift_monitor_runs.check_count + 1, "
                        "last_checked_at = excluded.last_checked_at",
                        (
                            uuid.uuid4().hex,
                            organization_id,
                            str(production["registry_id"]),
                            model_run_id,
                            dataset_id,
                            int(production["version"]),
                            source_fingerprint,
                            drift_status,
                            labels_available,
                            report_json,
                            now,
                            now,
                        ),
                    )
                    if drift_status in ALERT_STATUSES:
                        record_audit_event(
                            session,
                            organization_id=organization_id,
                            actor_user_id=None,
                            action=f"model.drift.alert.{drift_status.removesuffix('_drift_signal')}",
                            resource_type="model_run",
                            resource_id=model_run_id,
                            outcome="success",
                            request_id="scheduled-drift-monitor",
                            details={
                                "dataset_id": dataset_id,
                                "registry_version": int(production["version"]),
                                "drift_status": drift_status,
                                "labels_available": labels_available,
                                "source_fingerprint": source_fingerprint,
                            },
                        )
                processed += 1
                if drift_status in ALERT_STATUSES:
                    alert_count += 1
                    alerts.append({
                        "model_run_id": model_run_id,
                        "dataset_id": dataset_id,
                        "status": drift_status,
                        "labels_available": labels_available,
                    })
            except Exception as exc:
                failures.append({
                    "model_run_id": model_run_id,
                    "dataset_id": dataset_id,
                    "error": f"Monitoring failed ({type(exc).__name__}).",
                })

    return {
        "organization_id": organization_id,
        "production_models_seen": len(production_models),
        "pairs_processed": processed,
        "unchanged_pairs_skipped": skipped_unchanged,
        "alerts_recorded": alert_count,
        "alerts": alerts,
        "failures": failures,
        "delayed_outcome_note": (
            "Predictive performance is measured only when uploaded comparison data includes "
            "valid target labels. Re-upload or update the dataset with matured outcomes; a "
            "feature-only scan is not evidence of accuracy drift."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--organization-id",
        default=os.environ.get("BANKPROPENSITY_ORG_ID"),
        help="One organization UUID. Required to preserve tenant-scoped access.",
    )
    parser.add_argument("--max-pairs", type=int, default=250)
    args = parser.parse_args()
    if not args.organization_id:
        parser.error("Set BANKPROPENSITY_ORG_ID or pass --organization-id.")

    environment = os.environ.get("BANKPROPENSITY_ENV", "development").strip().lower()
    data_root = Path(
        os.environ.get("BANKPROPENSITY_INSTANCE", Path.cwd() / "instance")
    ).resolve()
    if environment == "production":
        database_url = os.environ.get("BANKPROPENSITY_MONITOR_DATABASE_URL", "").strip()
        if not database_url:
            parser.error(
                "Set BANKPROPENSITY_MONITOR_DATABASE_URL to a dedicated monitor-runtime "
                "PostgreSQL login using sslmode=verify-full."
            )
    else:
        database_url = (
            os.environ.get("BANKPROPENSITY_MONITOR_DATABASE_URL", "").strip()
            or os.environ.get("BANKPROPENSITY_DATABASE_URL", "").strip()
        )
        if not database_url:
            default_db = data_root / "bankpropensity.db"
            database_url = f"sqlite:///{default_db.as_posix()}"
    database = Database(
        database_url,
        require_tls=environment == "production",
        ca_file=os.environ.get("BANKPROPENSITY_POSTGRES_CA_FILE"),
    )
    if environment == "production":
        validate_postgres_monitor_role(database)

    signing_key = resolve_signing_key(
        os.environ.get("BANKPROPENSITY_ARTIFACT_SIGNING_KEY"),
        environment=environment,
        key_path=data_root / ".artifact-signing-key",
    )
    store = create_storage(
        data_root,
        signing_key=signing_key,
        encryption_key=os.environ.get("BANKPROPENSITY_STORAGE_ENCRYPTION_KEY"),
    )
    try:
        result = run_scheduled_drift_monitor(
            database,
            store,
            organization_id=args.organization_id,
            max_pairs=args.max_pairs,
        )
    finally:
        database.close()
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
    return 1 if result["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
