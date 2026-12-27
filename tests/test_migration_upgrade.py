"""Exercise the SQLite model_runs constraint migration against a populated old schema."""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

from bankpropensity.db import Database


ROOT = Path(__file__).resolve().parents[1]


def test_sqlite_upgrade_preserves_model_rows_and_foreign_key_integrity(tmp_path):
    migration_root = tmp_path / 'migrations'
    sqlite_root = migration_root / 'sqlite'
    sqlite_root.mkdir(parents=True)
    shutil.copy2(ROOT / 'migrations' / 'sqlite' / '0001_initial.sql', sqlite_root)
    db = Database(f"sqlite:///{(tmp_path / 'upgrade.db').as_posix()}")
    db.apply_migrations(migration_root)

    org_id = str(uuid.uuid4())
    user_id = str(uuid.uuid4())
    dataset_id = uuid.uuid4().hex
    model_id = uuid.uuid4().hex
    created = '2026-12-27T00:00:00+00:00'
    with db.transaction(org_id=org_id, user_id=user_id, immediate=True) as session:
        session.execute(
            'INSERT INTO organizations (id, name, slug, created_at) VALUES (?, ?, ?, ?)',
            (org_id, 'Migration Test', 'migration-test', created),
        )
        session.execute(
            'INSERT INTO users '
            '(id, email, password_hash, display_name, password_changed_at, created_at) '
            'VALUES (?, ?, ?, ?, ?, ?)',
            (user_id, 'migration@example.test', 'x' * 64, 'Migration User', created, created),
        )
        session.execute(
            'INSERT INTO memberships (organization_id, user_id, role, created_at) '
            "VALUES (?, ?, 'owner', ?)",
            (org_id, user_id, created),
        )
        session.execute(
            'INSERT INTO datasets '
            '(id, organization_id, created_by, filename, extension, object_key, '
            'row_count, column_count, status, created_at) '
            "VALUES (?, ?, ?, 'migration.csv', '.csv', ?, 1, 1, 'ready', ?)",
            (dataset_id, org_id, user_id, f'datasets/{dataset_id}/data.csv', created),
        )
        session.execute(
            'INSERT INTO model_runs '
            '(id, organization_id, dataset_id, created_by, status, created_at) '
            "VALUES (?, ?, ?, ?, 'succeeded', ?)",
            (model_id, org_id, dataset_id, user_id, created),
        )

    shutil.copy2(
        ROOT / 'migrations' / 'sqlite' / '0007_model_run_deleting_status.sql',
        sqlite_root,
    )
    result = db.apply_migrations(migration_root)
    assert any(
        item['version'] == '0007_model_run_deleting_status' and item['status'] == 'applied'
        for item in result
    )

    with db.transaction(org_id=org_id, user_id=user_id, immediate=True) as session:
        session.execute(
            "UPDATE model_runs SET status = 'deleting' WHERE organization_id = ? AND id = ?",
            (org_id, model_id),
        )
        row = session.fetchone(
            'SELECT status, dataset_id, created_by FROM model_runs WHERE id = ?',
            (model_id,),
        )
        violations = session.fetchall('PRAGMA foreign_key_check')
    assert row == {'status': 'deleting', 'dataset_id': dataset_id, 'created_by': user_id}
    assert violations == []
    db.close()
