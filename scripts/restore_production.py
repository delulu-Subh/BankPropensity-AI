"""Verify and restore an encrypted PostgreSQL + artifact backup into a new instance path."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

from bankpropensity.artifacts import is_placeholder_secret
from bankpropensity.backup import (
    BackupError,
    download_encrypted_backup_from_s3,
    restore_encrypted_backup,
)
from bankpropensity.storage import S3Storage, create_storage


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    backup_source = parser.add_mutually_exclusive_group(required=True)
    backup_source.add_argument(
        "--backup-file",
        type=Path,
        help="Existing encrypted local .bpbackup file.",
    )
    backup_source.add_argument(
        "--backup-s3-uri",
        help="Exact s3://bucket/object URI of an encrypted backup.",
    )
    parser.add_argument(
        "--target-instance",
        required=True,
        type=Path,
        help="New, non-existent path for the restored persistent artifact volume.",
    )
    parser.add_argument(
        "--confirm-database-name",
        required=True,
        help="Exact database name from the target BANKPROPENSITY_ADMIN_DATABASE_URL.",
    )
    parser.add_argument(
        "--runtime-uid",
        type=int,
        default=10001,
        help="Application container UID that must own restored artifacts (default: 10001).",
    )
    parser.add_argument(
        "--runtime-gid",
        type=int,
        default=10001,
        help="Application container GID that must own restored artifacts (default: 10001).",
    )
    args = parser.parse_args()

    dsn = os.environ.get("BANKPROPENSITY_ADMIN_DATABASE_URL", "").strip()
    secret = os.environ.get("BANKPROPENSITY_BACKUP_ENCRYPTION_KEY", "")
    if not dsn:
        parser.error("Set BANKPROPENSITY_ADMIN_DATABASE_URL to the verified-TLS restore admin DSN.")
    if not secret:
        parser.error("Set BANKPROPENSITY_BACKUP_ENCRYPTION_KEY from your secret manager.")

    storage_backend = os.environ.get(
        "BANKPROPENSITY_STORAGE_BACKEND", "filesystem"
    ).strip().lower()
    storage_key = os.environ.get("BANKPROPENSITY_STORAGE_ENCRYPTION_KEY", "")
    if storage_backend == "s3":
        if len(storage_key) < 32 or is_placeholder_secret(storage_key):
            parser.error(
                "S3 restore requires BANKPROPENSITY_STORAGE_ENCRYPTION_KEY."
            )
        # Check the destination prefix before restoring PostgreSQL. An existing
        # object set is never overwritten by an operator restore.
        try:
            with tempfile.TemporaryDirectory(
                prefix="bankpropensity-s3-restore-preflight-"
            ) as temporary:
                preflight_store = create_storage(
                    Path(temporary) / "cache",
                    signing_key=os.environ.get("BANKPROPENSITY_ARTIFACT_SIGNING_KEY"),
                    encryption_key=storage_key,
                )
                if not isinstance(preflight_store, S3Storage):
                    raise BackupError("S3 restore backend initialization failed.")
                preflight_store.require_empty_prefix()
        except Exception as exc:
            print(
                "S3 restore preflight failed before database changes: "
                f"{exc.__class__.__name__}: {exc}",
                file=sys.stderr,
            )
            return 1
    elif storage_backend != "filesystem":
        parser.error("BANKPROPENSITY_STORAGE_BACKEND must be filesystem or s3.")

    try:
        if args.backup_s3_uri:
            with tempfile.TemporaryDirectory(
                prefix="bankpropensity-backup-download-"
            ) as temporary:
                downloaded_backup = download_encrypted_backup_from_s3(
                    args.backup_s3_uri,
                    Path(temporary) / "backup.bpbackup",
                )
                manifest = restore_encrypted_backup(
                    backup_file=downloaded_backup,
                    dsn=dsn,
                    target_instance=args.target_instance,
                    confirmed_database=args.confirm_database_name,
                    encryption_secret=secret,
                    runtime_uid=args.runtime_uid,
                    runtime_gid=args.runtime_gid,
                )
        else:
            manifest = restore_encrypted_backup(
                backup_file=args.backup_file,
                dsn=dsn,
                target_instance=args.target_instance,
                confirmed_database=args.confirm_database_name,
                encryption_secret=secret,
                runtime_uid=args.runtime_uid,
                runtime_gid=args.runtime_gid,
            )
    except BackupError as exc:
        print(f"Restore failed: {exc}", file=sys.stderr)
        return 1

    imported_s3_files = None
    if storage_backend == "s3":
        try:
            object_store = create_storage(
                args.target_instance,
                signing_key=os.environ.get("BANKPROPENSITY_ARTIFACT_SIGNING_KEY"),
                encryption_key=storage_key,
            )
            if not isinstance(object_store, S3Storage):
                raise BackupError("S3 restore backend initialization failed.")
            imported_s3_files = object_store.import_backup_snapshot(
                args.target_instance
            )
        except Exception as exc:
            print(
                "PostgreSQL and local artifact restore completed, but S3 publication "
                "failed. Keep services stopped; local restored files were preserved. "
                "Retry with scripts/publish_s3_restore_snapshot.py. Failure type: "
                f"{exc.__class__.__name__}.",
                file=sys.stderr,
            )
            return 1

    print(f"Restored backup ID: {manifest['backup_id']}")
    print(f"Restored database: {manifest['database_name']}")
    print(f"Restored artifact files: {manifest['instance_file_count']}")
    print(f"Restored artifact path: {args.target_instance}")
    if imported_s3_files is not None:
        print(f"Objects imported into the S3 artifact prefix: {imported_s3_files}")
    print(
        "Keep web and worker stopped until runtime roles and application keys are verified."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
