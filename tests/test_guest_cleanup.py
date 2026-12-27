"""Tests for guest workspace abuse limits and retention cleanup."""

from datetime import datetime, timedelta, timezone

import pytest

from bankpropensity.auth import GuestWorkspaceLimitExceeded, create_guest_workspace_context
from bankpropensity.db import Database
from bankpropensity.guest_cleanup import cleanup_expired_guest_workspaces
from bankpropensity.storage import Storage, new_id


def _database(tmp_path):
    db = Database(f"sqlite:///{(tmp_path / 'guest-lifecycle.db').as_posix()}")
    db.apply_migrations()
    return db


def test_guest_workspace_creation_has_a_persistent_per_ip_and_global_limit(tmp_path):
    db = _database(tmp_path)
    first = create_guest_workspace_context(db, source_ip='203.0.113.10', max_per_hour=2)
    second = create_guest_workspace_context(db, source_ip='203.0.113.10', max_per_hour=2)
    assert first['organization_id'] != second['organization_id']
    with pytest.raises(GuestWorkspaceLimitExceeded):
        create_guest_workspace_context(db, source_ip='203.0.113.10', max_per_hour=2)
    with pytest.raises(GuestWorkspaceLimitExceeded):
        create_guest_workspace_context(
            db, source_ip='203.0.113.11', max_per_hour=10, max_active_workspaces=2
        )


def test_expired_guest_cleanup_removes_files_and_leaves_disabled_tombstones(tmp_path):
    db = _database(tmp_path)
    guest = create_guest_workspace_context(db, source_ip='203.0.113.12')
    org_id, user_id = guest['organization_id'], guest['user_id']
    store = Storage(tmp_path / 'storage')
    dataset_id = new_id()
    dataset_dir = store.dataset_dir(dataset_id)
    dataset_dir.mkdir(parents=True)
    (dataset_dir / 'data.csv').write_text('age,target\\n30,yes\\n', encoding='utf-8')
    old = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    with db.transaction(org_id=org_id, user_id=user_id, immediate=True) as session:
        session.execute(
            'INSERT INTO datasets '
            '(id, organization_id, created_by, filename, extension, object_key, metadata, '
            'metadata_schema_version, row_count, column_count, size_bytes, sha256, '
            'status, created_at) '
            "VALUES (?, ?, ?, ?, '.csv', ?, '{}', 2, 1, 2, 20, NULL, 'ready', ?)",
            (dataset_id, org_id, user_id, 'guest.csv', f'datasets/{dataset_id}/data.csv', old),
        )
        session.execute('UPDATE organizations SET created_at = ? WHERE id = ?', (old, org_id))
    assert cleanup_expired_guest_workspaces(db, store, retention_hours=24) == 1
    assert not dataset_dir.exists()
    with db.transaction() as session:
        remaining_datasets = session.scalar(
            'SELECT COUNT(*) FROM datasets WHERE organization_id = ?',
            (org_id,),
        )
        assert remaining_datasets == 0
        assert session.scalar('SELECT is_active FROM users WHERE id = ?', (user_id,)) == 0
        assert session.scalar('SELECT disabled_at FROM organizations WHERE id = ?', (org_id,))
