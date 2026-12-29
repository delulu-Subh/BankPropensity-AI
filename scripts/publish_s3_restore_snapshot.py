"""Retry publication of an already-restored local artifact snapshot to S3."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from bankpropensity.artifacts import is_placeholder_secret
from bankpropensity.storage import S3Storage, create_storage


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--instance",
        type=Path,
        required=True,
        help="Existing local artifact snapshot produced by restore_production.py.",
    )
    args = parser.parse_args(argv)

    storage_key = os.environ.get("BANKPROPENSITY_STORAGE_ENCRYPTION_KEY", "")
    if len(storage_key) < 32 or is_placeholder_secret(storage_key):
        parser.error("Set BANKPROPENSITY_STORAGE_ENCRYPTION_KEY from the secret manager.")
    if os.environ.get("BANKPROPENSITY_STORAGE_BACKEND", "").strip().lower() != "s3":
        parser.error("Set BANKPROPENSITY_STORAGE_BACKEND=s3 for snapshot publication.")

    try:
        store = create_storage(
            args.instance,
            signing_key=os.environ.get("BANKPROPENSITY_ARTIFACT_SIGNING_KEY"),
            encryption_key=storage_key,
        )
        if not isinstance(store, S3Storage):
            raise RuntimeError("S3 storage backend initialization failed.")
        count = store.import_backup_snapshot(args.instance)
    except Exception as exc:
        print(
            "S3 restore snapshot publication failed: "
            f"{exc.__class__.__name__}. Keep services stopped and inspect the target prefix.",
            file=sys.stderr,
        )
        return 1

    print(f"Restored artifact objects published to S3: {count}")
    print("Verify the bucket prefix and load test models before enabling services.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
