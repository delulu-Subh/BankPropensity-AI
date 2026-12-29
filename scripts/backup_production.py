"""Create a checksummed, AES-GCM encrypted PostgreSQL + artifact backup."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

from bankpropensity.artifacts import is_placeholder_secret
from bankpropensity.backup import BackupError, create_encrypted_backup
from bankpropensity.storage import S3Storage, create_storage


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
        help=(
            "Optional s3://bucket/prefix destination; boto3 uses the configured "
            "AWS credential chain."
        ),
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
        storage_backend = os.environ.get(
            "BANKPROPENSITY_STORAGE_BACKEND", "filesystem"
        ).strip().lower()
        if storage_backend == "s3":
            storage_key = os.environ.get("BANKPROPENSITY_STORAGE_ENCRYPTION_KEY", "")
            if len(storage_key) < 32 or is_placeholder_secret(storage_key):
                raise BackupError(
                    "S3 artifact backup requires BANKPROPENSITY_STORAGE_ENCRYPTION_KEY."
                )
            with tempfile.TemporaryDirectory(
                prefix="bankpropensity-s3-backup-"
            ) as temporary:
                object_store = create_storage(
                    args.instance,
                    signing_key=os.environ.get("BANKPROPENSITY_ARTIFACT_SIGNING_KEY"),
                    encryption_key=storage_key,
                )
                if not isinstance(object_store, S3Storage):
                    raise BackupError(
                        "S3 storage backend selection did not produce S3Storage."
                    )
                snapshot = Path(temporary) / "instance"
                file_count = object_store.materialize_backup_snapshot(snapshot)
                path = create_encrypted_backup(
                    dsn=dsn,
                    instance=snapshot,
                    output_dir=args.output_dir,
                    encryption_secret=secret,
                    upload_uri=args.s3_uri,
                )
        elif storage_backend == "filesystem":
            file_count = sum(
                1 for item in args.instance.rglob("*") if item.is_file()
            ) if args.instance.exists() else 0
            path = create_encrypted_backup(
                dsn=dsn,
                instance=args.instance,
                output_dir=args.output_dir,
                encryption_secret=secret,
                upload_uri=args.s3_uri,
            )
        else:
            raise BackupError(
                "BANKPROPENSITY_STORAGE_BACKEND must be filesystem or s3."
            )
    except BackupError as exc:
        print(f"Backup failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(
            "Backup failed before completion: "
            f"{exc.__class__.__name__}. Check storage access and operator logs.",
            file=sys.stderr,
        )
        return 1

    print(f"Encrypted backup created: {path}")
    print(f"Artifact files included: {file_count}")
    if args.s3_uri:
        print("Encrypted backup uploaded to the configured S3 destination.")
    print("Keep the backup encryption key outside the backup bucket and test restore regularly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
