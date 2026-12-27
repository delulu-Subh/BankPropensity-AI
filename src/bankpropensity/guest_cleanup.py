"""Bounded cleanup of expired anonymous demo workspaces."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from bankpropensity.db import Database, json_loads, utcnow_iso
from bankpropensity.jobs import _cleanup_staged_batch_input
from bankpropensity.storage import Storage, validate_id

logger = logging.getLogger('bankpropensity.guest_cleanup')


def cleanup_expired_guest_workspaces(
    db: Database,
    store: Storage,
    *,
    retention_hours: int = 24,
    batch_size: int = 25,
) -> int:
    """Delete data for expired SQLite guests and retain minimal audit tombstones.

    Guest sessions expire after eight hours. The default 24-hour retention window
    provides a grace period before deletion. Organizations and users remain as
    disabled tombstones because append-only audit events reference those records.
    """
    if db.backend != 'sqlite':
        return 0
    retention = max(9, min(int(retention_hours), 24 * 30))
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=retention)).isoformat()
    with db.transaction() as session:
        candidates = session.fetchall(
            "SELECT id FROM organizations WHERE slug LIKE 'guest-%' "
            'AND disabled_at IS NULL AND created_at < ? ORDER BY created_at LIMIT ?',
            (cutoff, max(1, min(int(batch_size), 100))),
        )
    cleaned = 0
    for candidate in candidates:
        organization_id = str(candidate['id'])
        with db.transaction(org_id=organization_id) as session:
            organization = session.fetchone(
                "SELECT id FROM organizations WHERE id = ? AND slug LIKE 'guest-%' "
                'AND disabled_at IS NULL',
                (organization_id,),
            )
            if organization is None:
                continue
            active_jobs = int(
                session.scalar(
                    "SELECT COUNT(*) FROM jobs WHERE organization_id = ? "
                    "AND status IN ('queued', 'running')",
                    (organization_id,),
                ) or 0
            )
            if active_jobs:
                continue
            datasets = session.fetchall(
                'SELECT id FROM datasets WHERE organization_id = ?', (organization_id,)
            )
            models = session.fetchall(
                'SELECT id FROM model_runs WHERE organization_id = ?', (organization_id,)
            )
            job_rows = session.fetchall(
                'SELECT payload, result FROM jobs WHERE organization_id = ?', (organization_id,)
            )
        try:
            for row in datasets:
                store.delete_dataset_files(str(row['id']))
            for row in models:
                store.delete_model_files(str(row['id']))
            for job in job_rows:
                payload: Any = json_loads(job.get('payload'), {})
                result: Any = json_loads(job.get('result'), {})
                if isinstance(payload, dict):
                    _cleanup_staged_batch_input(store, payload)
                if isinstance(result, dict):
                    export_id = result.get('export_id')
                    extension = result.get('extension')
                    if isinstance(export_id, str) and isinstance(extension, str):
                        try:
                            store.delete_export_file(validate_id(export_id), extension)
                        except (ValueError, OSError):
                                            logger.warning(
                                'Skipping invalid export reference in guest cleanup.'
                            )
        except Exception:
            logger.exception(
                'Guest file cleanup failed; retaining workspace for retry id=%s',
                organization_id,
            )
            continue
        now = utcnow_iso()
        with db.transaction(org_id=organization_id, immediate=True) as session:
            session.execute(
                'DELETE FROM idempotency_keys WHERE organization_id = ?',
                (organization_id,),
            )
            session.execute('DELETE FROM job_outbox WHERE organization_id = ?', (organization_id,))
            session.execute('DELETE FROM jobs WHERE organization_id = ?', (organization_id,))
            session.execute('DELETE FROM model_runs WHERE organization_id = ?', (organization_id,))
            session.execute('DELETE FROM datasets WHERE organization_id = ?', (organization_id,))
            session.execute(
                'UPDATE users SET is_active = 0 WHERE id IN '
                '(SELECT user_id FROM memberships WHERE organization_id = ?)',
                (organization_id,),
            )
            session.execute('DELETE FROM memberships WHERE organization_id = ?', (organization_id,))
            session.execute(
                'UPDATE organizations SET disabled_at = ? WHERE id = ?',
                (now, organization_id),
            )
        cleaned += 1
    return cleaned
