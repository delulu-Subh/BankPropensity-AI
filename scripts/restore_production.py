"""Verify and restore an encrypted PostgreSQL + artifact backup into a new instance path."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from bankpropensity.backup import BackupError, restore_encrypted_backup


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backup-file", required=True, type=Path)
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

    try:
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

    print(f"Restored backup ID: {manifest['backup_id']}")
    print(f"Restored database: {manifest['database_name']}")
    print(f"Restored artifact files: {manifest['instance_file_count']}")
    print(f"Restored artifact path: {args.target_instance}")
    print(
        "Keep web and worker stopped until runtime roles and application keys are verified."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
