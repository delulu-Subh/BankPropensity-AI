import shutil
import sqlite3
from pathlib import Path

from bankpropensity.auth import create_organization, provision_user
from bankpropensity.db import Database
from bankpropensity.jobs import enqueue_job
from bankpropensity.storage import new_id


def test_sqlite_upgrade_preserves_jobs_outbox_and_idempotency_and_accepts_new_kind(tmp_path):
    migrations_source = Path(__file__).resolve().parents[1] / "migrations" / "sqlite"
    legacy_root = tmp_path / "legacy_migrations"
    legacy_sqlite = legacy_root / "sqlite"
    legacy_sqlite.mkdir(parents=True)

    for migration in sorted(migrations_source.glob("*.sql")):
        if migration.stem <= "0009":
            shutil.copyfile(migration, legacy_sqlite / migration.name)

    database_path = tmp_path / "upgrade.sqlite"
    db = Database(f"sqlite:///{database_path.as_posix()}")
    db.apply_migrations(migrations_root=legacy_root)

    organization = create_organization(
        db,
        name="Migration Preservation",
        slug="migration-preservation",
    )
    user = provision_user(
        db,
        organization_id=organization["id"],
        email="migration-owner@example.test",
        password="MigrationOwner!123",
        display_name="Migration Owner",
        role="owner",
    )
    dataset_id = new_id()
    with db.transaction(org_id=organization["id"], immediate=True) as session:
        session.execute(
            "INSERT INTO datasets "
            "(id, organization_id, created_by, filename, extension, object_key, metadata, "
            "metadata_schema_version, row_count, column_count, size_bytes, sha256, status, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                dataset_id,
                organization["id"],
                user["id"],
                "migration.csv",
                ".csv",
                f"datasets/{dataset_id}/data.csv",
                "{}",
                2,
                10,
                2,
                100,
                "a" * 64,
                "ready",
                "2026-01-01T00:00:00+00:00",
            ),
        )

    original_job = enqueue_job(
        db,
        organization_id=organization["id"],
        requested_by=user["id"],
        kind="train",
        dataset_id=dataset_id,
        payload={"target_column": "subscribed"},
        idempotency_key="legacy-training-job",
    )
    original_job_id = original_job["id"]

    with db.transaction(org_id=organization["id"]) as session:
        before_outbox = session.fetchone(
            "SELECT * FROM job_outbox WHERE organization_id = ? AND job_id = ?",
            (organization["id"], original_job_id),
        )
        before_idempotency = session.fetchone(
            "SELECT * FROM idempotency_keys WHERE organization_id = ? AND job_id = ?",
            (organization["id"], original_job_id),
        )
    assert before_outbox is not None
    assert before_idempotency is not None

    # Apply the newly numbered migration to the already-initialized database.
    applied = db.apply_migrations()
    assert any(
        item["version"] == "0010_unsupervised_job_kind"
        and item["status"] == "applied"
        for item in applied
    )

    with db.transaction(org_id=organization["id"]) as session:
        preserved_job = session.fetchone(
            "SELECT id, kind, status, dataset_id FROM jobs "
            "WHERE organization_id = ? AND id = ?",
            (organization["id"], original_job_id),
        )
        preserved_outbox = session.fetchone(
            "SELECT id, status, job_id FROM job_outbox "
            "WHERE organization_id = ? AND job_id = ?",
            (organization["id"], original_job_id),
        )
        preserved_idempotency = session.fetchone(
            "SELECT idempotency_key, job_id FROM idempotency_keys "
            "WHERE organization_id = ? AND job_id = ?",
            (organization["id"], original_job_id),
        )

    assert preserved_job == {
        "id": original_job_id,
        "kind": "train",
        "status": "queued",
        "dataset_id": dataset_id,
    }
    assert preserved_outbox["id"] == before_outbox["id"]
    assert preserved_outbox["status"] == before_outbox["status"]
    assert preserved_idempotency["idempotency_key"] == "legacy-training-job"
    assert preserved_idempotency["job_id"] == original_job_id

    unsupervised_job = enqueue_job(
        db,
        organization_id=organization["id"],
        requested_by=user["id"],
        kind="unsupervised_analysis",
        dataset_id=dataset_id,
        payload={"method": "kmeans", "cluster_count": 2},
        idempotency_key="new-unsupervised-job",
    )
    assert unsupervised_job["kind"] == "unsupervised_analysis"
    assert unsupervised_job["dataset_id"] == dataset_id

    forecast_job = enqueue_job(
        db,
        organization_id=organization["id"],
        requested_by=user["id"],
        kind="time_series_forecast",
        dataset_id=dataset_id,
        payload={
            "date_column": "created_at",
            "target_column": "balance",
            "frequency": "M",
            "aggregation": "sum",
            "horizon": 12,
        },
        idempotency_key="new-time-series-forecast",
    )
    assert forecast_job["kind"] == "time_series_forecast"
    assert forecast_job["dataset_id"] == dataset_id

    with sqlite3.connect(database_path) as connection:
        violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        index_names = {
            row[1] for row in connection.execute("PRAGMA index_list('jobs')").fetchall()
        }
    assert violations == []
    assert "jobs_export_lookup_idx" in index_names
    db.close()
