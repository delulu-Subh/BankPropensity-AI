"""Tests for preserving pre-database dataset folders during an upgrade."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pandas as pd

from bankpropensity.db import Database
from bankpropensity.storage import STORAGE_ENCRYPTION_MAGIC, Storage
from scripts.import_legacy_datasets import import_legacy_datasets


def _seed_owner(db: Database) -> tuple[str, str]:
    organization_id = str(uuid.uuid4())
    user_id = str(uuid.uuid4())
    now = "2026-01-01T00:00:00+00:00"
    with db.transaction(immediate=True) as session:
        session.execute(
            "INSERT INTO organizations (id, name, slug, created_at) VALUES (?, ?, ?, ?)",
            (organization_id, "Migration Test", f"migration-{organization_id[:8]}", now),
        )
        session.execute(
            "INSERT INTO users "
            "(id, email, password_hash, display_name, is_active, password_changed_at, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, f"{user_id}@example.test", "x" * 64, "Migration Owner", 1, now, now),
        )
        session.execute(
            "INSERT INTO memberships (organization_id, user_id, role, created_at) "
            "VALUES (?, ?, 'owner', ?)",
            (organization_id, user_id, now),
        )
    return organization_id, user_id


def test_legacy_dataset_import_is_dry_run_first_backed_up_and_idempotent(tmp_path: Path) -> None:
    instance_root = tmp_path / "instance"
    dataset_id = uuid.uuid4().hex
    dataset_dir = instance_root / "datasets" / dataset_id
    dataset_dir.mkdir(parents=True)
    frame = pd.DataFrame(
        {"age": list(range(20)), "subscribed": ["yes"] * 10 + ["no"] * 10}
    )
    frame.to_csv(dataset_dir / "data.csv", index=False)
    old_metadata = {
        "filename": "campaign.csv",
        "created_at": "2026-01-01T00:00:00+00:00",
        "profile": {
            "preview": [{"age": 999}],
            "columns": [{"name": "age", "sample_values": [22, 41]}],
        },
    }
    metadata_path = dataset_dir / "metadata.json"
    metadata_path.write_text(json.dumps(old_metadata), encoding="utf-8")

    db = Database(f"sqlite:///{(instance_root / 'bankpropensity.db').as_posix()}")
    db.apply_migrations()
    organization_id, user_id = _seed_owner(db)

    dry_run = import_legacy_datasets(
        instance_root,
        db,
        organization_id=organization_id,
        user_id=user_id,
        apply=False,
    )
    assert dry_run["importable"] == 1
    assert dry_run["imported"] == 0
    assert json.loads(metadata_path.read_text(encoding="utf-8")) == old_metadata

    applied = import_legacy_datasets(
        instance_root,
        db,
        organization_id=organization_id,
        user_id=user_id,
        apply=True,
    )
    assert applied["imported"] == 1
    assert applied["backup_dir"]
    backup_file = Path(applied["backup_dir"]) / f"{dataset_id}_metadata.json"
    assert json.loads(backup_file.read_text(encoding="utf-8")) == old_metadata

    with db.transaction(org_id=organization_id) as session:
        row = session.fetchone(
            "SELECT id, filename, row_count, metadata FROM datasets "
            "WHERE organization_id = ? AND id = ?",
            (organization_id, dataset_id),
        )
    assert row is not None
    assert row["filename"] == "campaign.csv"
    assert row["row_count"] == 20
    imported_metadata = json.loads(row["metadata"])
    assert imported_metadata["profile"]["preview"] == []
    assert "sample_values" not in json.dumps(imported_metadata)
    assert (dataset_dir / "data.csv").is_file()

    second_apply = import_legacy_datasets(
        instance_root,
        db,
        organization_id=organization_id,
        user_id=user_id,
        apply=True,
    )
    assert second_apply["imported"] == 0
    assert second_apply["skipped"] == 1



def test_legacy_dataset_import_encrypts_files_and_backup_when_key_is_configured(
    tmp_path: Path, monkeypatch
) -> None:
    instance_root = tmp_path / "instance-encrypted"
    dataset_id = uuid.uuid4().hex
    dataset_dir = instance_root / "datasets" / dataset_id
    dataset_dir.mkdir(parents=True)
    frame = pd.DataFrame(
        {"age": list(range(20)), "subscribed": ["yes"] * 10 + ["no"] * 10}
    )
    frame.to_csv(dataset_dir / "data.csv", index=False)
    legacy_metadata = {
        "filename": "campaign.csv",
        "created_at": "2026-01-01T00:00:00+00:00",
        "profile": {"preview": [{"age": 999}], "columns": []},
    }
    metadata_path = dataset_dir / "metadata.json"
    metadata_path.write_text(json.dumps(legacy_metadata), encoding="utf-8")

    db = Database(f"sqlite:///{(instance_root / 'bankpropensity.db').as_posix()}")
    db.apply_migrations()
    organization_id, user_id = _seed_owner(db)
    encryption_key = "legacy-import-encryption-key-0123456789"
    monkeypatch.setenv("BANKPROPENSITY_STORAGE_ENCRYPTION_KEY", encryption_key)

    result = import_legacy_datasets(
        instance_root,
        db,
        organization_id=organization_id,
        user_id=user_id,
        apply=True,
    )

    backup_path = Path(result["backup_dir"]) / f"{dataset_id}_metadata.json"
    assert (dataset_dir / "data.csv").read_bytes().startswith(STORAGE_ENCRYPTION_MAGIC)
    assert metadata_path.read_bytes().startswith(STORAGE_ENCRYPTION_MAGIC)
    assert backup_path.read_bytes().startswith(STORAGE_ENCRYPTION_MAGIC)

    encrypted_store = Storage(instance_root, encryption_key=encryption_key)
    pd.testing.assert_frame_equal(encrypted_store.load_dataset(dataset_id), frame)
    saved_backup = json.loads(encrypted_store.read_secure_file(backup_path).decode("utf-8"))
    assert saved_backup == legacy_metadata
