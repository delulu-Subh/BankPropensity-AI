"""Register datasets from the pre-database instance layout in an organization.

This command is a dry run by default. It preserves the existing CSV files, backs up
legacy metadata before replacing it with privacy-preserving metadata, and inserts
organization-scoped dataset records into the new application database.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from bankpropensity.auth import record_audit_event
from bankpropensity.data.io import read_dataset, validate_and_sanitize_filename
from bankpropensity.data.profiling import profile_dataset
from bankpropensity.db import Database, json_dumps, utcnow_iso
from bankpropensity.storage import ID_PATTERN, Storage, _assert_no_symlink_ancestors


def _created_at(metadata: dict[str, Any], data_path: Path) -> str:
    value = metadata.get("created_at")
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc).isoformat()
        except ValueError:
            pass
    return datetime.fromtimestamp(data_path.stat().st_mtime, tz=timezone.utc).isoformat()


def _prepare_legacy_dataset(
    store: Storage,
    dataset_dir: Path,
    *,
    organization_id: str,
) -> dict[str, Any]:
    if dataset_dir.is_symlink() or not dataset_dir.is_dir():
        raise ValueError("Dataset directory is not a regular directory.")
    dataset_id = dataset_dir.name
    if not ID_PATTERN.fullmatch(dataset_id):
        raise ValueError("Invalid legacy dataset identifier.")

    metadata_path = dataset_dir / "metadata.json"
    data_path = dataset_dir / "data.csv"
    if metadata_path.is_symlink() or data_path.is_symlink():
        raise ValueError("Legacy dataset contains a symlink; refusing to import it.")
    if not metadata_path.is_file() or not data_path.is_file():
        raise ValueError("Legacy dataset is missing metadata.json or data.csv.")
    if metadata_path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("Legacy metadata exceeds the 2 MiB import limit.")
    if data_path.stat().st_size > 20 * 1024 * 1024:
        raise ValueError("Legacy dataset exceeds the 20 MiB upload/import limit.")

    legacy_metadata = json.loads(store.read_secure_file(metadata_path).decode("utf-8"))
    if not isinstance(legacy_metadata, dict):
        raise ValueError("Legacy metadata is not a JSON object.")

    raw_name = str(legacy_metadata.get("filename") or f"legacy-{dataset_id}.csv")
    filename, extension = validate_and_sanitize_filename(raw_name)
    data_bytes = store.read_secure_file(data_path)
    frame = read_dataset(io.BytesIO(data_bytes), filename)
    if frame.empty or len(frame.columns) == 0:
        raise ValueError("Dataset is empty or has no columns.")

    profile = profile_dataset(frame)
    digest = hashlib.sha256(data_bytes).hexdigest()
    size_bytes = len(data_bytes)
    created_at = _created_at(legacy_metadata, data_path)
    safe_metadata = {
        "schema_version": 2,
        "filename": filename,
        "extension": extension,
        "created_at": created_at,
        "rows": int(len(frame)),
        "columns_count": int(len(frame.columns)),
        "organization_id": organization_id,
        "profile": profile,
        "column_dtypes": {str(column): str(dtype) for column, dtype in frame.dtypes.items()},
        "sha256": digest,
        "size_bytes": size_bytes,
        "legacy_imported_at": utcnow_iso(),
    }
    return safe_metadata


def import_legacy_datasets(
    instance_root: Path,
    db: Database,
    *,
    organization_id: str,
    user_id: str,
    apply: bool = False,
) -> dict[str, Any]:
    instance_root = _assert_no_symlink_ancestors(instance_root)
    datasets_dir = instance_root / "datasets"
    if datasets_dir.is_symlink() or not datasets_dir.is_dir():
        return {"scanned": 0, "importable": 0, "imported": 0, "skipped": 0, "details": []}

    # Confirm the target actor is an active member of the destination organization.
    with db.transaction(org_id=organization_id, user_id=user_id) as session:
        membership = session.fetchone(
            "SELECT u.id FROM users u JOIN memberships m ON m.user_id = u.id "
            "JOIN organizations o ON o.id = m.organization_id "
            "WHERE u.id = ? AND m.organization_id = ? AND u.is_active = ? "
            "AND o.disabled_at IS NULL",
            (user_id, organization_id, True if db.backend == "postgres" else 1),
        )
    if not membership:
        raise ValueError("The specified user is not an active member of the target organization.")

    store = Storage(
        instance_root,
        encryption_key=os.environ.get("BANKPROPENSITY_STORAGE_ENCRYPTION_KEY"),
    )
    backup_dir = instance_root / (
        f"legacy_import_backup_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
    )
    if backup_dir.is_symlink():
        raise ValueError("Refusing to use a symlink as the legacy metadata backup directory.")
    details: list[dict[str, str]] = []
    scanned = importable = imported = skipped = 0

    for dataset_dir in sorted(datasets_dir.iterdir()):
        if (
            dataset_dir.is_symlink()
            or not dataset_dir.is_dir()
            or not ID_PATTERN.fullmatch(dataset_dir.name)
        ):
            continue
        scanned += 1
        dataset_id = dataset_dir.name
        with db.transaction(org_id=organization_id) as session:
            existing = session.fetchone(
                "SELECT id FROM datasets WHERE organization_id = ? AND id = ?",
                (organization_id, dataset_id),
            )
        if existing:
            skipped += 1
            details.append({"dataset_id": dataset_id, "status": "already_registered"})
            continue

        try:
            metadata = _prepare_legacy_dataset(
                store, dataset_dir, organization_id=organization_id
            )
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            skipped += 1
            details.append(
                {"dataset_id": dataset_id, "status": "skipped", "reason": exc.__class__.__name__}
            )
            continue

        importable += 1
        if not apply:
            details.append({"dataset_id": dataset_id, "status": "dry_run"})
            continue

        metadata_path = dataset_dir / "metadata.json"
        data_path = dataset_dir / "data.csv"
        backup_path: Path | None = None
        try:
            backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            backup_path = backup_dir / f"{dataset_id}_metadata.json"
            legacy_metadata_bytes = store.read_secure_file(metadata_path)
            legacy_data_bytes = store.read_secure_file(data_path)
            # The backup, original CSV, and replacement metadata all follow the
            # same encryption policy. Dry-run never reaches this write path.
            store.write_secure_file(backup_path, legacy_metadata_bytes)
            store.write_secure_file(data_path, legacy_data_bytes)
            store.write_metadata_file(metadata_path, metadata)
            with db.transaction(org_id=organization_id, user_id=user_id, immediate=True) as session:
                session.execute(
                    "INSERT INTO datasets "
                    "(id, organization_id, created_by, filename, extension, object_key, metadata, "
                    "metadata_schema_version, row_count, column_count, size_bytes, sha256, "
                    "status, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 2, ?, ?, ?, ?, 'ready', ?)",
                    (
                        dataset_id,
                        organization_id,
                        user_id,
                        metadata["filename"],
                        metadata["extension"],
                        f"datasets/{dataset_id}/data.csv",
                        json_dumps(metadata),
                        metadata["rows"],
                        metadata["columns_count"],
                        metadata["size_bytes"],
                        metadata["sha256"],
                        metadata["created_at"],
                    ),
                )
                record_audit_event(
                    session,
                    organization_id=organization_id,
                    actor_user_id=user_id,
                    action="dataset.legacy_imported",
                    resource_type="dataset",
                    resource_id=dataset_id,
                    outcome="success",
                    details={"source": "legacy_instance"},
                )
            imported += 1
            details.append({"dataset_id": dataset_id, "status": "imported"})
        except Exception:
            if backup_path is not None and backup_path.is_file():
                original_metadata = store.read_secure_file(backup_path)
                store.write_secure_file(metadata_path, original_metadata)
            raise

    models_dir = instance_root / "models"
    legacy_model_count = (
        sum(
            1
            for entry in models_dir.iterdir()
            if not entry.is_symlink() and entry.is_dir() and ID_PATTERN.fullmatch(entry.name)
        )
        if models_dir.is_dir() and not models_dir.is_symlink()
        else 0
    )
    return {
        "scanned": scanned,
        "importable": importable,
        "imported": imported,
        "skipped": skipped,
        "backup_dir": str(backup_dir) if apply and imported else None,
        "legacy_model_directories_preserved": legacy_model_count,
        "model_import_note": (
            "Legacy model bundles are preserved but not registered. Importing joblib files would "
            "execute pickle deserialization and requires a separate explicit trust decision; "
            "retrain from imported datasets in this version."
        ),
        "details": details,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Register pre-database datasets in a BankPropensity organization."
    )
    parser.add_argument(
        "--instance",
        default=os.environ.get("BANKPROPENSITY_INSTANCE", "instance"),
        help="Existing instance storage root",
    )
    parser.add_argument("--org-id", required=True, help="Destination organization UUID")
    parser.add_argument("--user-id", required=True, help="Active member who owns imported records")
    parser.add_argument("--apply", action="store_true", help="Back up metadata and import records")
    args = parser.parse_args(argv)

    db = Database(
        os.environ.get(
            "BANKPROPENSITY_DATABASE_URL",
            f"sqlite:///{(Path(args.instance).resolve() / 'bankpropensity.db').as_posix()}",
        )
    )
    report = import_legacy_datasets(
        Path(args.instance),
        db,
        organization_id=args.org_id,
        user_id=args.user_id,
        apply=args.apply,
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
