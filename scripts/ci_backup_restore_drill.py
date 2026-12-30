"""Run an isolated PostgreSQL + artifact backup/restore recovery drill in CI.

This measures restore code in disposable CI containers only. It does not establish
production RPO/RTO or an off-site backup objective.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import psycopg

from bankpropensity.backup import create_encrypted_backup, restore_encrypted_backup


def main() -> int:
    source_dsn = os.environ["BANKPROPENSITY_TEST_SOURCE_DSN"]
    target_dsn = os.environ["BANKPROPENSITY_TEST_TARGET_DSN"]
    backup_secret = os.environ["BANKPROPENSITY_BACKUP_ENCRYPTION_KEY"]
    expected_database = "bankpropensity"
    marker_value = "ci-recovery-marker-" + datetime.now(timezone.utc).strftime(
        "%Y%m%dT%H%M%S%fZ"
    )

    with psycopg.connect(source_dsn) as source:
        source.execute(
            "CREATE TABLE IF NOT EXISTS public.ci_restore_drill_marker ("
            "id integer PRIMARY KEY, marker_value text NOT NULL, "
            "created_at timestamptz NOT NULL)"
        )
        source.execute("DELETE FROM public.ci_restore_drill_marker")
        source.execute(
            "INSERT INTO public.ci_restore_drill_marker (id, marker_value, created_at) "
            "VALUES (1, %s, %s)",
            (marker_value, datetime.now(timezone.utc)),
        )
        source.commit()

    with tempfile.TemporaryDirectory(prefix="bankpropensity-ci-recovery-") as temp:
        root = Path(temp)
        source_instance = root / "source-instance"
        source_instance.mkdir()
        artifact_marker = source_instance / "ci-recovery-artifact.txt"
        artifact_marker.write_text(marker_value, encoding="utf-8")
        backup_dir = root / "encrypted-backups"
        backup_started = time.perf_counter()
        backup_file = create_encrypted_backup(
            dsn=source_dsn,
            instance=source_instance,
            output_dir=backup_dir,
            encryption_secret=backup_secret,
        )
        backup_seconds = time.perf_counter() - backup_started
        backup_size_bytes = backup_file.stat().st_size

        restored_instance = root / "restored-instance"
        restore_started = time.perf_counter()
        manifest = restore_encrypted_backup(
            backup_file=backup_file,
            dsn=target_dsn,
            target_instance=restored_instance,
            confirmed_database=expected_database,
            encryption_secret=backup_secret,
            runtime_uid=os.getuid() if hasattr(os, "getuid") else None,
            runtime_gid=os.getgid() if hasattr(os, "getgid") else None,
        )
        restore_seconds = time.perf_counter() - restore_started

        with psycopg.connect(target_dsn) as target:
            restored_row = target.execute(
                "SELECT marker_value FROM public.ci_restore_drill_marker WHERE id = 1"
            ).fetchone()
            restored_table_count = target.execute(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema = 'public'"
            ).fetchone()[0]
        restored_artifact = restored_instance / "ci-recovery-artifact.txt"
        if restored_row is None or restored_row[0] != marker_value:
            raise RuntimeError("Database marker did not survive the isolated restore.")
        if not restored_artifact.is_file():
            raise RuntimeError("Artifact marker file was not restored.")
        if restored_artifact.read_text(encoding="utf-8") != marker_value:
            raise RuntimeError("Restored artifact marker content did not match.")
        if restored_table_count < 1:
            raise RuntimeError("Restored database did not contain the expected schema.")

        report = {
            "drill_version": 1,
            "environment": "disposable_github_actions_postgresql_16",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "backup_encryption": "AES-256-GCM authenticated envelope",
            "database_tls": "sslmode=verify-full",
            "database_name": expected_database,
            "manifest_backup_id": manifest["backup_id"],
            "database_marker_restored": True,
            "artifact_marker_restored": True,
            "restored_public_table_count": int(restored_table_count),
            "backup_seconds_observed": round(backup_seconds, 4),
            "restore_seconds_observed": round(restore_seconds, 4),
            "backup_file_bytes": int(backup_size_bytes),
            "rpo_production_measured": False,
            "rto_production_measured": False,
            "production_rpo_rto_note": (
                "The drill restored a known marker committed before the backup. "
                "This verifies snapshot inclusion, not a production RPO in minutes."
            ),
            "restore_timing_scope": (
                "pg_dump/encryption and decrypt/pg_restore/artifact extraction in "
                "pre-started disposable containers; excludes infrastructure provisioning, "
                "DNS, service warm-up, secret retrieval, traffic cutover and external "
                "object-store/network latency."
            ),
            "offsite_backup_verified": False,
        }
        output = Path("artifacts/ci_backup_restore_drill.json")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
