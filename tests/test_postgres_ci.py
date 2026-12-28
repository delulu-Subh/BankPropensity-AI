"""Live PostgreSQL checks for tenant RLS and web/worker database-role separation.

Set BANKPROPENSITY_TEST_ADMIN_DSN, BANKPROPENSITY_TEST_WEB_DSN, and
BANKPROPENSITY_TEST_WORKER_DSN after applying all migrations as a PostgreSQL superuser.
"""

from __future__ import annotations

import hashlib
import os
import uuid

import pytest

psycopg = pytest.importorskip("psycopg")

ADMIN_DSN = os.environ.get("BANKPROPENSITY_TEST_ADMIN_DSN", "")
WEB_DSN = os.environ.get("BANKPROPENSITY_TEST_WEB_DSN", "")
WORKER_DSN = os.environ.get("BANKPROPENSITY_TEST_WORKER_DSN", "")
if not (ADMIN_DSN and WEB_DSN and WORKER_DSN):
    pytest.skip(
        "requires PostgreSQL admin, web-runtime, and worker-runtime DSNs",
        allow_module_level=True,
    )

from bankpropensity.auth import record_audit_event  # noqa: E402
from bankpropensity.db import Database, validate_postgres_runtime_role  # noqa: E402


def test_postgres_tenant_rls_and_worker_role_separation():
    org_a, org_b = uuid.uuid4(), uuid.uuid4()
    user_a, user_b = uuid.uuid4(), uuid.uuid4()
    dataset_a, dataset_b = uuid.uuid4().hex, uuid.uuid4().hex
    model_id = uuid.uuid4().hex
    job_id = uuid.uuid4()
    suffix = uuid.uuid4().hex[:10]

    with psycopg.connect(ADMIN_DSN) as admin:
        admin.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (%s, %s, %s), (%s, %s, %s)",
            (org_a, "CI Tenant A", f"ci-a-{suffix}", org_b, "CI Tenant B", f"ci-b-{suffix}"),
        )
        admin.execute(
            "INSERT INTO users (id, email, password_hash, display_name) "
            "VALUES (%s, %s, %s, %s), (%s, %s, %s, %s)",
            (
                user_a, f"a-{suffix}@example.test", "x" * 64, "CI User A",
                user_b, f"b-{suffix}@example.test", "x" * 64, "CI User B",
            ),
        )
        admin.execute(
            "INSERT INTO memberships (organization_id, user_id, role) "
            "VALUES (%s, %s, 'owner'), (%s, %s, 'owner')",
            (org_a, user_a, org_b, user_b),
        )
        admin.execute(
            "INSERT INTO datasets "
            "(id, organization_id, created_by, filename, extension, object_key, row_count, "
            "column_count, status) VALUES (%s, %s, %s, 'a.csv', '.csv', "
            "'datasets/a.csv', 1, 1, 'ready'), "
            "(%s, %s, %s, 'b.csv', '.csv', 'datasets/b.csv', 1, 1, 'ready')",
            (dataset_a, org_a, user_a, dataset_b, org_b, user_b),
        )
        admin.execute(
            "INSERT INTO model_runs "
            "(id, organization_id, dataset_id, created_by, status, created_at) "
            "VALUES (%s, %s, %s, %s, 'succeeded', now())",
            (model_id, org_a, dataset_a, user_a),
        )
        model_b = uuid.uuid4().hex
        admin.execute(
            "INSERT INTO model_runs "
            "(id, organization_id, dataset_id, created_by, status, created_at) "
            "VALUES (%s, %s, %s, %s, 'succeeded', now())",
            (model_b, org_b, dataset_b, user_b),
        )
        admin.execute(
            "UPDATE datasets SET status = 'deleting' WHERE id = %s",
            (dataset_b,),
        )
        admin.execute(
            "INSERT INTO jobs "
            "(id, organization_id, requested_by, kind, dataset_id, status, attempt_count, "
            "max_attempts, worker_id, heartbeat_at, created_at, started_at) "
            "VALUES (%s, %s, %s, 'train', %s, 'running', 0, 3, 'dead-worker', "
            "now() - interval '1 hour', now() - interval '2 hours', now() - interval '1 hour')",
            (job_id, org_a, user_a, dataset_a),
        )
        admin.execute(
            "INSERT INTO job_outbox (organization_id, job_id, event_type, status) "
            "VALUES (%s, %s, 'job_enqueued', 'dispatched')",
            (org_a, job_id),
        )

    try:
        web_db = Database(WEB_DSN)
        validate_postgres_runtime_role(web_db, worker=False)
        with web_db.transaction(org_id=str(org_a), user_id=str(user_a)) as session:
            visible_a = session.fetchall("SELECT id FROM datasets ORDER BY id")
            visible_identity = session.fetchone(
                "SELECT id, email, display_name, is_active, password_changed_at, "
                "session_version FROM users WHERE id = ?",
                (str(user_a),),
            )
        assert visible_identity is not None
        assert visible_identity["email"] == f"a-{suffix}@example.test"
        with web_db.transaction(org_id=str(org_a), user_id=str(user_a)) as session:
            record_audit_event(
                session,
                organization_id=str(org_a),
                actor_user_id=str(user_a),
                action="ci.source_ip_hash",
                resource_type="test",
                source_ip="192.0.2.123",
            )
            audit = session.fetchone(
                "SELECT source_ip, source_ip_hash FROM audit_events "
                "WHERE organization_id = ? AND action = ?",
                (str(org_a), "ci.source_ip_hash"),
            )
        assert audit is not None
        assert audit["source_ip"] is None
        assert audit["source_ip_hash"] == hashlib.sha256(
            b"192.0.2.123"
        ).hexdigest()
        with web_db.transaction(org_id=str(org_b), user_id=str(user_b)) as session:
            visible_b = session.fetchall("SELECT id FROM datasets ORDER BY id")
        assert [row["id"].strip() for row in visible_a] == [dataset_a]
        assert [row["id"].strip() for row in visible_b] == [dataset_b]
        with web_db.transaction(org_id=str(org_a), user_id=str(user_a)) as session:
            session.execute(
                "UPDATE model_runs SET status = 'deleting' "
                "WHERE organization_id = ? AND id = ?",
                (str(org_a), model_id),
            )
            deletion_state = session.fetchone(
                "SELECT status FROM model_runs WHERE organization_id = ? AND id = ?",
                (str(org_a), model_id),
            )
        assert deletion_state["status"] == "deleting"
        web_db.close()

        # The web login may authenticate users but cannot read password hashes directly
        # or invoke cross-tenant job maintenance.
        with psycopg.connect(WEB_DSN, autocommit=True) as web:
            identity = web.execute(
                "SELECT rolsuper, rolbypassrls, rolcanlogin "
                "FROM pg_roles WHERE rolname = current_user"
            ).fetchone()
            assert identity == (False, False, True)
            assert web.execute(
                "SELECT * FROM lookup_user_for_login(%s::citext)",
                (f"missing-{suffix}@example.test",),
            ).fetchone() is None
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                web.execute("SELECT password_hash FROM users LIMIT 1").fetchone()
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                web.execute("SELECT * FROM claim_next_queued_job('web-must-not-claim')").fetchone()
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                web.execute(
                    "SELECT * FROM claim_deleting_datasets('web-must-not-clean', 10, 300)"
                ).fetchone()
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                web.execute("SELECT record_worker_heartbeat('web-must-not-write')").fetchone()
            assert web.execute("SELECT worker_heartbeat_is_fresh(90)").fetchone()[0] is False
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                web.execute("SELECT * FROM worker_heartbeats").fetchone()

        # The isolated worker login can reclaim a stale job and claim it, without BYPASSRLS.
        worker_db = Database(WORKER_DSN)
        validate_postgres_runtime_role(worker_db, worker=True)
        worker_db.close()
        with psycopg.connect(WORKER_DSN, autocommit=True) as worker:
            identity = worker.execute(
                "SELECT rolsuper, rolbypassrls, rolcanlogin "
                "FROM pg_roles WHERE rolname = current_user"
            ).fetchone()
            assert identity == (False, False, True)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                worker.execute(
                    "SELECT * FROM lookup_user_for_login(%s::citext)",
                    (f"a-{suffix}@example.test",),
                ).fetchone()
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                worker.execute("SELECT id, email FROM users LIMIT 1").fetchone()
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                worker.execute("SELECT password_hash FROM users LIMIT 1").fetchone()
            reclaimed = worker.execute("SELECT reclaim_stale_jobs(300)").fetchone()[0]
            assert reclaimed == 1
            claimed = worker.execute(
                "SELECT id FROM claim_next_queued_job('ci-worker')"
            ).fetchone()
            assert claimed is not None and claimed[0] == job_id
            claimed_datasets = worker.execute(
                "SELECT resource_id, organization_id "
                "FROM claim_deleting_datasets('ci-cleanup', 10, 300)"
            ).fetchall()
            assert (dataset_b, org_b) in claimed_datasets
            claimed_models = worker.execute(
                "SELECT resource_id, organization_id "
                "FROM claim_deleting_models('ci-cleanup', 10, 300)"
            ).fetchall()
            assert (model_id, org_a) in claimed_models
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                worker.execute("SELECT purge_expired_idempotency_keys(10)").fetchone()
            worker.execute("SELECT record_worker_heartbeat(%s)", ("ci-worker-heartbeat",))
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                worker.execute("SELECT worker_heartbeat_is_fresh(90)").fetchone()
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                worker.execute("SELECT * FROM worker_heartbeats").fetchone()

        with psycopg.connect(WEB_DSN, autocommit=True) as web:
            assert web.execute("SELECT worker_heartbeat_is_fresh(90)").fetchone()[0] is True
    finally:
        with psycopg.connect(ADMIN_DSN) as admin:
            admin.execute(
                "DELETE FROM job_outbox WHERE organization_id IN (%s, %s)",
                (org_a, org_b),
            )
            admin.execute("DELETE FROM jobs WHERE organization_id IN (%s, %s)", (org_a, org_b))
            admin.execute(
                "DELETE FROM model_runs WHERE organization_id IN (%s, %s)",
                (org_a, org_b),
            )
            admin.execute("DELETE FROM datasets WHERE organization_id IN (%s, %s)", (org_a, org_b))
            admin.execute(
                "DELETE FROM memberships WHERE organization_id IN (%s, %s)",
                (org_a, org_b),
            )
            admin.execute(
                "DELETE FROM audit_events WHERE organization_id IN (%s, %s)",
                (org_a, org_b),
            )
            admin.execute("DELETE FROM users WHERE id IN (%s, %s)", (user_a, user_b))
            admin.execute("DELETE FROM organizations WHERE id IN (%s, %s)", (org_a, org_b))
