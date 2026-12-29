"""Create a checksummed, AES-GCM encrypted PostgreSQL + artifact backup."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from bankpropensity.backup import BackupError, create_encrypted_backup


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--instance",
        type=Path,
        default=Path(os.environ.get("BANKPROPENSITY_INSTANCE", "instance")),
        help="Persistent artifact directory shared by web and worker.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("backups"),
        help="Local directory for the encrypted backup file.",
    )
    parser.add_argument(
        "--s3-uri",
        help="Optional s3://bucket/prefix destination; AWS CLI credentials are used.",
    )
    parser.add_argument(
        "--confirm-quiesced",
        action="store_true",
        help="Confirm web ingress and all workers are stopped and no writes are in flight.",
    )
    args = parser.parse_args()

    if not args.confirm_quiesced:
        parser.error(
            "Stop web ingress and all workers first, then pass --confirm-quiesced. "
            "The command cannot independently prove that writes have stopped."
        )
    dsn = os.environ.get("BANKPROPENSITY_ADMIN_DATABASE_URL", "").strip()
    secret = os.environ.get("BANKPROPENSITY_BACKUP_ENCRYPTION_KEY", "")
    if not dsn:
        parser.error(
            "Set BANKPROPENSITY_ADMIN_DATABASE_URL to a verified-TLS "
            "backup/migration role DSN."
        )
    if not secret:
        parser.error("Set BANKPROPENSITY_BACKUP_ENCRYPTION_KEY from your secret manager.")

    try:
        path = create_encrypted_backup(
            dsn=dsn,
            instance=args.instance,
            output_dir=args.output_dir,
            encryption_secret=secret,
            upload_uri=args.s3_uri,
        )
    except BackupError as exc:
        print(f"Backup failed: {exc}", file=sys.stderr)
        return 1

    print(f"Encrypted backup created: {path}")
    if args.s3_uri:
        print("Encrypted backup uploaded to the configured S3 destination.")
    print("Keep the backup encryption key outside the backup bucket and test restore regularly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
