"""Live PostgreSQL checks for tenant RLS and web/worker database-role separation.

Set BANKPROPENSITY_TEST_ADMIN_DSN, BANKPROPENSITY_TEST_WEB_DSN, and
BANKPROPENSITY_TEST_WORKER_DSN after applying all migrations as a PostgreSQL superuser.
"""

from __future__ import annotations

import hashlib
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

psycopg = pytest.importorskip("psycopg")

ADMIN_DSN = os.environ.get("BANKPROPENSITY_TEST_ADMIN_DSN", "")
WEB_DSN = os.environ.get("BANKPROPENSITY_TEST_WEB_DSN", "")
WORKER_DSN = os.environ.get("BANKPROPENSITY_TEST_WORKER_DSN", "")
MONITOR_DSN = os.environ.get("BANKPROPENSITY_TEST_MONITOR_DSN", "")
if not (ADMIN_DSN and WEB_DSN and WORKER_DSN and MONITOR_DSN):
    pytest.skip(
        "requires PostgreSQL admin, web-runtime, worker-runtime, and monitor-runtime DSNs",
        allow_module_level=True,
    )

from bankpropensity.auth import record_audit_event  # noqa: E402
from bankpropensity.db import (  # noqa: E402
    Database,
    validate_postgres_monitor_role,
    validate_postgres_runtime_role,
)


def _postgres_worker_child_claim_and_block(notify_pipe, worker_dsn: str) -> None:
    """Claim one real PostgreSQL job, enter report execution, and remain killable."""
    import os
    import time
    import traceback

    import bankpropensity.jobs as jobs_module
    from bankpropensity.db import Database
    from bankpropensity.jobs import claim_next_job, execute_job

    class FakeStore:
        def load_model(self, *_args, **_kwargs):
            return {"model": "postgres-worker-process-test"}

        def model_metadata(self, *_args, **_kwargs):
            return {"report": "postgres-worker-process-test"}

        def save_export(self, *_args, **_kwargs):
            raise AssertionError("The blocked report must never reach export persistence.")

        def delete_export_file(self, *_args, **_kwargs):
            return None

    db = None
    try:
        db = Database(worker_dsn)
        job = claim_next_job(db, worker_id="ci-killed-worker-A")
        if job is None:
            notify_pipe.send(("child_error", "No queued job was claimable."))
            return
        notify_pipe.send(
            ("claimed", str(job["id"]), int(job["attempt_count"]), job["worker_id"])
        )

        def block_report(*_args, **_kwargs):
            notify_pipe.send(("report_started", os.getpid()))
            while True:
                time.sleep(1)

        jobs_module.build_decision_report = block_report
        execute_job(db, FakeStore(), job)
        notify_pipe.send(("unexpected_completion", str(job["id"])))
    except BaseException:
        try:
            notify_pipe.send(("child_error", traceback.format_exc()))
        except Exception:
            pass
    finally:
        if db is not None:
            try:
                db.close()
            except Exception:
                pass
        try:
            notify_pipe.close()
        except Exception:
            pass


def _postgres_upload_child_crash_after_commit(
    notify_pipe,
    database_url: str,
    data_root: str,
    email: str,
    password: str,
    upload_request_key: str,
    csv_payload: bytes,
) -> None:
    """Run an upload and pause after PostgreSQL commits, before app code resumes."""
    import io
    import os
    import traceback

    from bankpropensity.web import create_app

    class CommitBarrierConnection:
        def __init__(self, connection):
            self.connection = connection
            self.saw_dataset_insert = False

        def cursor(self):
            connection = self.connection
            owner = self

            class CursorProxy:
                def __init__(self, cursor):
                    self.cursor = cursor

                def execute(self, query, params=()):
                    result = self.cursor.execute(query, params)
                    normalized = " ".join(str(query).lower().split())
                    if (
                        "insert into datasets" in normalized
                        and "upload_request_key" in normalized
                    ):
                        owner.saw_dataset_insert = True
                    return result

                def __getattr__(self, name):
                    return getattr(self.cursor, name)

            return CursorProxy(connection.cursor())

        def commit(self):
            self.connection.commit()
            if self.saw_dataset_insert:
                notify_pipe.send(("dataset_committed", os.getpid()))
                # The parent deliberately kills this process while it is here.
                notify_pipe.recv()

        def rollback(self):
            return self.connection.rollback()

        def close(self):
            return self.connection.close()

    app = None
    try:
        app = create_app(
            {
                "TESTING": True,
                "ENVIRONMENT": "test",
                "AUTO_MIGRATE": False,
                "CSRF_ENABLED": False,
                "SECRET_KEY": "postgres-process-crash-session-secret-0123456789",
                "ARTIFACT_SIGNING_KEY": (
                    "postgres-process-crash-signing-key-0123456789"
                ),
                "DATA_ROOT": data_root,
                "DATABASE_URL": database_url,
            }
        )
        db = app.extensions["db"]
        db.close()
        db._postgres_pool = None
        original_connect = db._connect_postgres
        db._connect_postgres = lambda: CommitBarrierConnection(original_connect())

        client = app.test_client()
        login = client.post(
            "/login",
            data={"email": email, "password": password},
        )
        if login.status_code != 302:
            raise AssertionError(f"Child login failed: HTTP {login.status_code}")
        response = client.post(
            "/datasets/upload",
            data={
                "upload_request_key": upload_request_key,
                "file": (io.BytesIO(csv_payload), "postgres-process-crash.csv"),
            },
            content_type="multipart/form-data",
        )
        notify_pipe.send(("unexpected_response", response.status_code))
    except BaseException:
        try:
            notify_pipe.send(("child_error", traceback.format_exc()))
        except Exception:
            pass
    finally:
        if app is not None:
            try:
                app.extensions["db"].close()
            except Exception:
                pass
        try:
            notify_pipe.close()
        except Exception:
            pass




def test_postgres_tenant_rls_and_worker_role_separation():
    org_a, org_b = uuid.uuid4(), uuid.uuid4()
    user_a, user_b = uuid.uuid4(), uuid.uuid4()
    dataset_a, dataset_b = uuid.uuid4().hex, uuid.uuid4().hex
    model_id, model_b_id = uuid.uuid4().hex, uuid.uuid4().hex
    job_id, job_b_id = uuid.uuid4(), uuid.uuid4()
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
            "VALUES (%s, %s, %s, %s, 'succeeded', now()), "
            "(%s, %s, %s, %s, 'succeeded', now())",
            (model_id, org_a, dataset_a, user_a, model_b_id, org_b, dataset_b, user_b),
        )
        admin.execute(
            "INSERT INTO jobs "
            "(id, organization_id, requested_by, kind, dataset_id, status, progress, "
            "attempt_count, max_attempts, worker_id, heartbeat_at, error_code, "
            "error_message, created_at, started_at) "
            "VALUES (%s, %s, %s, 'train', %s, 'running', 82, 0, 3, 'ci-worker', "
            "now() - interval '1 hour', 'previous_error', 'Previous attempt failed.', "
            "now() - interval '2 hours', now() - interval '1 hour'), "
            "(%s, %s, %s, 'train', %s, 'failed', 0, 1, 3, NULL, NULL, NULL, NULL, now(), now())",
            (job_id, org_a, user_a, dataset_a, job_b_id, org_b, user_b, dataset_b),
        )
        admin.execute(
            "INSERT INTO job_outbox (organization_id, job_id, event_type, status) "
            "VALUES (%s, %s, 'job_enqueued', 'dispatched'), "
            "(%s, %s, 'job_enqueued', 'dispatched')",
            (org_a, job_id, org_b, job_b_id),
        )
        admin.execute(
            "INSERT INTO idempotency_keys "
            "(organization_id, user_id, idempotency_key, request_sha256, job_id, expires_at) "
            "VALUES (%s, %s, %s, %s, %s, now() + interval '1 day'), "
            "(%s, %s, %s, %s, %s, now() + interval '1 day')",
            (
                org_a, user_a, f"ci-key-a-{suffix}", "a" * 64, job_id,
                org_b, user_b, f"ci-key-b-{suffix}", "b" * 64, job_b_id,
            ),
        )
        admin.execute(
            "INSERT INTO audit_events "
            "(organization_id, actor_user_id, action, resource_type, outcome) "
            "VALUES (%s, %s, %s, 'test', 'success')",
            (org_b, user_b, f"ci.tenant-b.{suffix}"),
        )

        legacy_ip_action = f"ci.legacy_source_ip.{suffix}"
        legacy_source_ip = "203.0.113.42"
        admin.execute(
            "INSERT INTO audit_events "
            "(organization_id, actor_user_id, action, resource_type, outcome, source_ip) "
            "VALUES (%s, %s, %s, 'privacy_backfill_test', 'success', %s)",
            (org_b, user_b, legacy_ip_action, legacy_source_ip),
        )
        # Mirror the migration-owner transaction used by migration 0013: disable
        # FORCE RLS only on this table, scrub the legacy values, then restore FORCE
        # before commit. The production web/worker roles never receive this ability.
        admin.execute("ALTER TABLE public.audit_events NO FORCE ROW LEVEL SECURITY")
        updated_ip_rows = admin.execute(
            "UPDATE public.audit_events "
            "SET source_ip_hash = encode(public.digest("
            "convert_to(host(source_ip), 'UTF8'), 'sha256'), 'hex'), source_ip = NULL "
            "WHERE source_ip IS NOT NULL RETURNING id"
        ).fetchall()
        admin.execute("ALTER TABLE public.audit_events FORCE ROW LEVEL SECURITY")
        assert len(updated_ip_rows) == 1
        legacy_ip_record = admin.execute(
            "SELECT source_ip::text, source_ip_hash FROM audit_events "
            "WHERE organization_id = %s AND action = %s",
            (org_b, legacy_ip_action),
        ).fetchone()
        assert legacy_ip_record == (
            None,
            hashlib.sha256(legacy_source_ip.encode("utf-8")).hexdigest(),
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

        # A forced failure after dataset metadata and audit writes must roll back both.
        rollback_dataset_id = uuid.uuid4().hex
        rollback_action = f"ci.rollback.{suffix}"
        with pytest.raises(RuntimeError, match="exercise PostgreSQL rollback"):
            with web_db.transaction(
                org_id=str(org_a), user_id=str(user_a)
            ) as session:
                session.execute(
                    "INSERT INTO datasets "
                    "(id, organization_id, created_by, filename, extension, object_key, "
                    "row_count, column_count, status) "
                    "VALUES (?, ?, ?, 'rollback.csv', '.csv', ?, 1, 1, 'ready')",
                    (
                        rollback_dataset_id,
                        str(org_a),
                        str(user_a),
                        f"datasets/{rollback_dataset_id}.csv",
                    ),
                )
                record_audit_event(
                    session,
                    organization_id=str(org_a),
                    actor_user_id=str(user_a),
                    action=rollback_action,
                    resource_type="dataset",
                    resource_id=rollback_dataset_id,
                )
                raise RuntimeError("exercise PostgreSQL rollback")

        with web_db.transaction(
            org_id=str(org_a), user_id=str(user_a)
        ) as session:
            rolled_back_dataset = session.fetchone(
                "SELECT id FROM datasets WHERE id = ?", (rollback_dataset_id,)
            )
            rolled_back_audit = session.fetchone(
                "SELECT id FROM audit_events WHERE organization_id = ? AND action = ?",
                (str(org_a), rollback_action),
            )
        assert rolled_back_dataset is None
        assert rolled_back_audit is None
        with web_db.transaction(org_id=str(org_b), user_id=str(user_b)) as session:
            visible_b = session.fetchall("SELECT id FROM datasets ORDER BY id")
        assert [row["id"].strip() for row in visible_a] == [dataset_a]
        assert [row["id"].strip() for row in visible_b] == [dataset_b]

        # Exercise every tenant RLS table through the real web login, not a superuser.
        def visible_ids(organization_id, user_id):
            with web_db.transaction(org_id=str(organization_id), user_id=str(user_id)) as session:
                return {
                    "organizations": [
                        row["id"] for row in session.fetchall("SELECT id FROM organizations")
                    ],
                    "users": [row["id"] for row in session.fetchall("SELECT id FROM users")],
                    "memberships": [
                        row["user_id"]
                        for row in session.fetchall("SELECT user_id FROM memberships")
                    ],
                    "datasets": [
                        row["id"].strip() for row in session.fetchall("SELECT id FROM datasets")
                    ],
                    "model_runs": [
                        row["id"].strip() for row in session.fetchall("SELECT id FROM model_runs")
                    ],
                    "jobs": [str(row["id"]) for row in session.fetchall("SELECT id FROM jobs")],
                    "job_outbox": [
                        str(row["job_id"])
                        for row in session.fetchall("SELECT job_id FROM job_outbox")
                    ],
                    "idempotency_keys": [
                        row["idempotency_key"]
                        for row in session.fetchall("SELECT idempotency_key FROM idempotency_keys")
                    ],
                    "audit_events": [
                        row["action"]
                        for row in session.fetchall(
                            "SELECT action FROM audit_events ORDER BY action"
                        )
                    ],
                }

        tenant_a_rows = visible_ids(org_a, user_a)
        tenant_b_rows = visible_ids(org_b, user_b)
        assert tenant_a_rows == {
            "organizations": [str(org_a)],
            "users": [str(user_a)],
            "memberships": [str(user_a)],
            "datasets": [dataset_a],
            "model_runs": [model_id],
            "jobs": [str(job_id)],
            "job_outbox": [str(job_id)],
            "idempotency_keys": [f"ci-key-a-{suffix}"],
            "audit_events": ["ci.source_ip_hash"],
        }
        assert tenant_b_rows == {
            "organizations": [str(org_b)],
            "users": [str(user_b)],
            "memberships": [str(user_b)],
            "datasets": [dataset_b],
            "model_runs": [model_b_id],
            "jobs": [str(job_b_id)],
            "job_outbox": [str(job_b_id)],
            "idempotency_keys": [f"ci-key-b-{suffix}"],
            "audit_events": [f"ci.legacy_source_ip.{suffix}", f"ci.tenant-b.{suffix}"],
        }

        # Confirm PostgreSQL is enforcing both ENABLE and FORCE RLS on every table.
        tenant_tables = (
            "organizations", "users", "memberships", "datasets", "model_runs",
            "jobs", "job_outbox", "idempotency_keys", "audit_events",
        )
        with psycopg.connect(ADMIN_DSN) as admin:
            definer_security = admin.execute(
                "SELECT rolcanlogin, rolsuper, rolbypassrls, rolinherit "
                "FROM pg_roles WHERE rolname = 'bankpropensity_definer'"
            ).fetchone()
            assert definer_security == (False, False, False, False)

            definer_audit_write_boundary = admin.execute(
                "SELECT has_table_privilege("
                "'bankpropensity_runtime', 'public.audit_events', 'UPDATE'), "
                "has_column_privilege("
                "'bankpropensity_definer', 'public.audit_events', 'source_ip', 'UPDATE'), "
                "has_column_privilege("
                "'bankpropensity_definer', 'public.audit_events', 'source_ip_hash', 'SELECT'), "
                "has_column_privilege("
                "'bankpropensity_definer', 'public.audit_events', 'source_ip_hash', 'UPDATE')"
            ).fetchone()
            assert definer_audit_write_boundary == (False, False, False, False)

            scoped_policies = admin.execute(
                "SELECT tablename, policyname FROM pg_policies "
                "WHERE schemaname = 'public' AND policyname IN ("
                "'users_definer_login_lookup', 'jobs_definer_queue_maintenance', "
                "'job_outbox_definer_queue_maintenance', "
                "'idempotency_definer_expiry_cleanup')"
            ).fetchall()
            assert {tuple(row) for row in scoped_policies} == {
                ("users", "users_definer_login_lookup"),
                ("jobs", "jobs_definer_queue_maintenance"),
                ("job_outbox", "job_outbox_definer_queue_maintenance"),
                ("idempotency_keys", "idempotency_definer_expiry_cleanup"),
            }

            policies = admin.execute(
                "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relname = ANY(%s)",
                (list(tenant_tables),),
            ).fetchall()
        enforced_tables = {
            name for name, enabled, forced in policies if enabled and forced
        }
        assert enforced_tables == set(tenant_tables)

        # A web tenant cannot insert rows owned by the other tenant. Each failing
        # statement runs in its own transaction so PostgreSQL abort semantics are tested.
        cross_tenant_inserts = (
            (
                "INSERT INTO datasets "
                "(id, organization_id, created_by, filename, extension, object_key, "
                "row_count, column_count, status) "
                "VALUES (?, ?, ?, 'forged.csv', '.csv', 'datasets/forged.csv', 1, 1, 'ready')",
                (uuid.uuid4().hex, str(org_b), str(user_b)),
            ),
            (
                "INSERT INTO model_runs "
                "(id, organization_id, dataset_id, created_by, status, created_at) "
                "VALUES (?, ?, ?, ?, 'succeeded', now())",
                (uuid.uuid4().hex, str(org_b), dataset_b, str(user_b)),
            ),
            (
                "INSERT INTO jobs "
                "(id, organization_id, requested_by, kind, dataset_id, status, created_at) "
                "VALUES (?, ?, ?, 'train', ?, 'queued', now())",
                (str(uuid.uuid4()), str(org_b), str(user_b), dataset_b),
            ),
            (
                "INSERT INTO job_outbox "
                "(organization_id, job_id, event_type, status) "
                "VALUES (?, ?, 'job_enqueued', 'pending')",
                (str(org_b), str(job_b_id)),
            ),
            (
                "INSERT INTO idempotency_keys "
                "(organization_id, user_id, idempotency_key, request_sha256, expires_at) "
                "VALUES (?, ?, ?, ?, now() + interval '1 day')",
                (str(org_b), str(user_b), f"forged-{suffix}", "c" * 64),
            ),
            (
                "INSERT INTO audit_events "
                "(organization_id, actor_user_id, action, resource_type, outcome) "
                "VALUES (?, ?, ?, 'test', 'success')",
                (str(org_b), str(user_b), f"forged.audit.{suffix}"),
            ),
        )
        for statement, parameters in cross_tenant_inserts:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with web_db.transaction(org_id=str(org_a), user_id=str(user_a)) as session:
                    session.execute(statement, parameters)

        # A tenant-scoped UPDATE against another tenant's row is a no-op, not a leak.
        with web_db.transaction(org_id=str(org_a), user_id=str(user_a)) as session:
            cursor = session.execute(
                "UPDATE model_runs SET status = 'deleted' WHERE organization_id = ? AND id = ?",
                (str(org_b), model_b_id),
            )
            assert cursor.rowcount == 0

        # Exercise cross-tenant UPDATE and DELETE across every tenant-owned table.
        # A zero-row RLS result or an explicit privilege denial is acceptable;
        # any changed row or successful cross-tenant mutation is a release failure.
        cross_tenant_mutation_targets = (
            ("organizations", "name", "id", str(org_b)),
            ("users", "display_name", "id", str(user_b)),
            ("memberships", "role", "organization_id", str(org_b)),
            ("datasets", "filename", "organization_id", str(org_b)),
            ("model_runs", "status", "organization_id", str(org_b)),
            ("jobs", "status", "organization_id", str(org_b)),
            ("job_outbox", "status", "organization_id", str(org_b)),
            ("idempotency_keys", "expires_at", "organization_id", str(org_b)),
            ("audit_events", "action", "organization_id", str(org_b)),
        )
        for table, column, tenant_column, foreign_tenant_id in cross_tenant_mutation_targets:
            statements = (
                f"UPDATE {table} SET {column} = {column} WHERE {tenant_column} = ?",
                f"DELETE FROM {table} WHERE {tenant_column} = ?",
            )
            for statement in statements:
                try:
                    with web_db.transaction(
                        org_id=str(org_a), user_id=str(user_a)
                    ) as session:
                        cursor = session.execute(statement, (foreign_tenant_id,))
                        assert cursor.rowcount == 0, (
                            f"Cross-tenant mutation unexpectedly affected {table}: "
                            f"{statement}"
                        )
                except psycopg.errors.InsufficientPrivilege:
                    # The role may be denied the mutation entirely; that is also safe.
                    continue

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

        # The isolated worker login can reclaim a stale job and claim it, without BYPASSRLS.
        worker_db = Database(WORKER_DSN)
        validate_postgres_runtime_role(worker_db, worker=True)
        # Worker data queries are still tenant-scoped even though queue claims use
        # SECURITY DEFINER functions that select the next job globally.
        with worker_db.transaction(
            org_id=str(org_a), user_id=str(user_a)
        ) as session:
            worker_visible = {
                "datasets": [
                    row["id"].strip()
                    for row in session.fetchall("SELECT id FROM datasets ORDER BY id")
                ],
                "model_runs": [
                    row["id"].strip()
                    for row in session.fetchall("SELECT id FROM model_runs ORDER BY id")
                ],
                "jobs": [
                    str(row["id"])
                    for row in session.fetchall("SELECT id FROM jobs ORDER BY id")
                ],
                "job_outbox": [
                    str(row["job_id"])
                    for row in session.fetchall("SELECT job_id FROM job_outbox ORDER BY job_id")
                ],
                "idempotency_keys": [
                    row["idempotency_key"]
                    for row in session.fetchall(
                        "SELECT idempotency_key FROM idempotency_keys ORDER BY idempotency_key"
                    )
                ],
                "audit_events": [
                    row["action"]
                    for row in session.fetchall("SELECT action FROM audit_events ORDER BY id")
                ],
            }
            cross_tenant_update = session.execute(
                "UPDATE jobs SET status = status WHERE organization_id = ? AND id = ?",
                (str(org_b), str(job_b_id)),
            )
            assert cross_tenant_update.rowcount == 0
            cross_tenant_delete = session.execute(
                "DELETE FROM idempotency_keys WHERE organization_id = ? AND user_id = ?",
                (str(org_b), str(user_b)),
            )
            assert cross_tenant_delete.rowcount == 0
        assert worker_visible == {
            "datasets": [dataset_a],
            "model_runs": [model_id],
            "jobs": [str(job_id)],
            "job_outbox": [str(job_id)],
            "idempotency_keys": [f"ci-key-a-{suffix}"],
            "audit_events": ["ci.source_ip_hash"],
        }

        worker_mutation_targets = (
            ("organizations", "name", "id", str(org_b)),
            ("users", "display_name", "id", str(user_b)),
            ("memberships", "role", "organization_id", str(org_b)),
            ("datasets", "status", "organization_id", str(org_b)),
            ("model_runs", "status", "organization_id", str(org_b)),
            ("jobs", "status", "organization_id", str(org_b)),
            ("job_outbox", "status", "organization_id", str(org_b)),
            ("idempotency_keys", "expires_at", "organization_id", str(org_b)),
            ("audit_events", "action", "organization_id", str(org_b)),
        )
        for table, column, tenant_column, foreign_tenant_id in worker_mutation_targets:
            statements = (
                f"UPDATE {table} SET {column} = {column} WHERE {tenant_column} = ?",
                f"DELETE FROM {table} WHERE {tenant_column} = ?",
            )
            for statement in statements:
                try:
                    with worker_db.transaction(
                        org_id=str(org_a), user_id=str(user_a)
                    ) as session:
                        cursor = session.execute(statement, (foreign_tenant_id,))
                        assert cursor.rowcount == 0, (
                            f"Worker cross-tenant mutation affected {table}: {statement}"
                        )
                except psycopg.errors.InsufficientPrivilege:
                    continue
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
                worker.execute("SELECT id FROM organizations LIMIT 1").fetchone()
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                worker.execute(
                    "SELECT organization_id, user_id FROM memberships LIMIT 1"
                ).fetchone()
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                worker.execute("SELECT id, email FROM users LIMIT 1").fetchone()
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                worker.execute("SELECT password_hash FROM users LIMIT 1").fetchone()
            reclaimed = worker.execute("SELECT reclaim_stale_jobs(300)").fetchone()[0]
            assert reclaimed == 1
            claimed = worker.execute(
                "SELECT id, status, progress, attempt_count, worker_id, "
                "error_code, error_message "
                "FROM claim_next_queued_job('ci-worker')"
            ).fetchone()
            assert claimed == (job_id, "running", 0, 1, "ci-worker", None, None)

            # Same worker identifier, new claim generation: stale attempt 0 must
            # no longer refresh the heartbeat, alter progress, or finish the job.
            with worker.transaction():
                worker.execute(
                    "SELECT set_config('app.current_org_id', %s, true), "
                    "set_config('app.current_user_id', %s, true)",
                    (str(org_a), str(user_a)),
                )
                stale_heartbeat = worker.execute(
                    "UPDATE jobs SET heartbeat_at = now() "
                    "WHERE organization_id = %s AND id = %s AND worker_id = %s "
                    "AND attempt_count = 0 AND status = 'running'",
                    (org_a, job_id, "ci-worker"),
                )
                stale_progress = worker.execute(
                    "UPDATE jobs SET progress = 99 "
                    "WHERE organization_id = %s AND id = %s AND worker_id = %s "
                    "AND attempt_count = 0 AND status = 'running'",
                    (org_a, job_id, "ci-worker"),
                )
                stale_terminal = worker.execute(
                    "UPDATE jobs SET status = 'succeeded', progress = 100, "
                    "completed_at = now() WHERE organization_id = %s AND id = %s "
                    "AND worker_id = %s AND attempt_count = 0 AND status = 'running'",
                    (org_a, job_id, "ci-worker"),
                )
                assert stale_heartbeat.rowcount == 0
                assert stale_progress.rowcount == 0
                assert stale_terminal.rowcount == 0
                current = worker.execute(
                    "SELECT status, progress, attempt_count, worker_id, "
                    "error_code, error_message FROM jobs "
                    "WHERE organization_id = %s AND id = %s",
                    (org_a, job_id),
                ).fetchone()
                assert current == ("running", 0, 1, "ci-worker", None, None)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                worker.execute("SELECT purge_expired_idempotency_keys(10)").fetchone()
    finally:
        with psycopg.connect(ADMIN_DSN) as admin:
            admin.execute(
                "DELETE FROM job_outbox WHERE organization_id IN (%s, %s)",
                (org_a, org_b),
            )
            admin.execute(
                "DELETE FROM idempotency_keys WHERE organization_id IN (%s, %s)",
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

def test_postgres_concurrent_worker_claims_skip_locked_rows_and_remain_unique():
    """Concurrent worker connections claim distinct jobs without blocking on a locked row."""
    organization_id = uuid.uuid4()
    user_id = uuid.uuid4()
    dataset_id = uuid.uuid4().hex
    suffix = uuid.uuid4().hex[:10]
    worker_count = 8
    job_ids = [uuid.uuid4() for _ in range(worker_count + 1)]
    blocker = None

    try:
        with psycopg.connect(ADMIN_DSN) as admin:
            admin.execute(
                "INSERT INTO organizations (id, name, slug) VALUES (%s, %s, %s)",
                (organization_id, "Concurrent Worker Claims", f"ci-claims-{suffix}"),
            )
            admin.execute(
                "INSERT INTO users (id, email, password_hash, display_name) "
                "VALUES (%s, %s, %s, %s)",
                (
                    user_id,
                    f"claims-{suffix}@example.test",
                    "x" * 64,
                    "Concurrent Claims Test",
                ),
            )
            admin.execute(
                "INSERT INTO memberships (organization_id, user_id, role) "
                "VALUES (%s, %s, 'owner')",
                (organization_id, user_id),
            )
            admin.execute(
                "INSERT INTO datasets "
                "(id, organization_id, created_by, filename, extension, object_key, "
                "row_count, column_count, status) "
                "VALUES (%s, %s, %s, 'claims.csv', '.csv', 'datasets/claims.csv', "
                "1, 1, 'ready')",
                (dataset_id, organization_id, user_id),
            )
            for job_id in job_ids:
                admin.execute(
                    "INSERT INTO jobs "
                    "(id, organization_id, requested_by, kind, dataset_id, status) "
                    "VALUES (%s, %s, %s, 'train', %s, 'queued')",
                    (job_id, organization_id, user_id, dataset_id),
                )
                admin.execute(
                    "INSERT INTO job_outbox "
                    "(organization_id, job_id, event_type, status) "
                    "VALUES (%s, %s, 'job_enqueued', 'pending')",
                    (organization_id, job_id),
                )

        # Hold a row lock on one queued job. The SKIP LOCKED claim function must
        # let other workers continue instead of waiting for this transaction.
        blocker = psycopg.connect(ADMIN_DSN)
        locked_row = blocker.execute(
            "SELECT id FROM jobs WHERE organization_id = %s "
            "ORDER BY created_at, id LIMIT 1 FOR UPDATE",
            (organization_id,),
        ).fetchone()
        assert locked_row is not None
        locked_job_id = locked_row[0]

        barrier = Barrier(worker_count)

        def claim(index: int):
            worker_id = f"ci-concurrent-worker-{index}"
            barrier.wait(timeout=15)
            with psycopg.connect(WORKER_DSN) as worker:
                row = worker.execute(
                    "SELECT id FROM claim_next_queued_job(%s)",
                    (worker_id,),
                ).fetchone()
            return None if row is None else (worker_id, row[0])

        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            parallel_claims = list(pool.map(claim, range(worker_count)))

        assert all(claimed is not None for claimed in parallel_claims)
        claimed_pairs = [claimed for claimed in parallel_claims if claimed is not None]
        claimed_ids = [claimed[1] for claimed in claimed_pairs]
        assert len(claimed_ids) == worker_count
        assert len(set(claimed_ids)) == worker_count
        assert locked_job_id not in claimed_ids
        assert set(claimed_ids) == set(job_ids) - {locked_job_id}

        # Once the lock is released, the remaining worker must claim that row.
        blocker.rollback()
        blocker.close()
        blocker = None
        final_worker_id = "ci-final-unlocked-worker"
        with psycopg.connect(WORKER_DSN) as worker:
            final_claim = worker.execute(
                "SELECT id FROM claim_next_queued_job(%s)",
                (final_worker_id,),
            ).fetchone()
        assert final_claim is not None and final_claim[0] == locked_job_id

        assignments = {job_id: worker_id for worker_id, job_id in claimed_pairs}
        assignments[locked_job_id] = final_worker_id
        with psycopg.connect(ADMIN_DSN) as admin:
            states = admin.execute(
                "SELECT id, status, attempt_count, worker_id FROM jobs "
                "WHERE organization_id = %s",
                (organization_id,),
            ).fetchall()
        assert len(states) == worker_count + 1
        assert {
            row[0]: (row[1], row[2], row[3]) for row in states
        } == {
            job_id: ("running", 1, worker_id)
            for job_id, worker_id in assignments.items()
        }
    finally:
        if blocker is not None:
            blocker.rollback()
            blocker.close()
        with psycopg.connect(ADMIN_DSN) as admin:
            admin.execute(
                "DELETE FROM job_outbox WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute(
                "DELETE FROM jobs WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute(
                "DELETE FROM datasets WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute(
                "DELETE FROM memberships WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute("DELETE FROM users WHERE id = %s", (user_id,))
            admin.execute("DELETE FROM organizations WHERE id = %s", (organization_id,))


def test_postgres_security_definer_function_privileges_are_least_privilege():
    """Pin the exact web/worker function grant matrix and definer-role boundary."""
    expected = {
        "lookup_user_for_login(citext)": (True, False, True, False, False, True),
        "purge_expired_idempotency_keys(integer)": (False, False, False, False, False, True),
        "claim_next_queued_job(text)": (False, True, False, True, False, True),
        "reclaim_stale_jobs(integer)": (False, True, False, True, False, True),
    }

    with psycopg.connect(WEB_DSN, autocommit=True) as web:
        web_login = web.execute("SELECT current_user").fetchone()[0]
    with psycopg.connect(WORKER_DSN, autocommit=True) as worker:
        worker_login = worker.execute("SELECT current_user").fetchone()[0]

    with psycopg.connect(ADMIN_DSN) as admin:
        rows = admin.execute(
            """
            WITH runtime_logins AS (
                SELECT %s::name AS web_login, %s::name AS worker_login
            )
            SELECT
                p.oid::regprocedure::text,
                owner.rolname,
                p.prosecdef,
                COALESCE(p.proconfig, ARRAY[]::text[]),
                has_function_privilege(runtime_logins.web_login, p.oid, 'EXECUTE'),
                has_function_privilege(runtime_logins.worker_login, p.oid, 'EXECUTE'),
                has_function_privilege('bankpropensity_web_runtime', p.oid, 'EXECUTE'),
                has_function_privilege('bankpropensity_worker_runtime', p.oid, 'EXECUTE'),
                has_function_privilege('bankpropensity_runtime', p.oid, 'EXECUTE'),
                has_function_privilege('bankpropensity_definer', p.oid, 'EXECUTE'),
                EXISTS (
                    SELECT 1
                    FROM aclexplode(
                        COALESCE(p.proacl, acldefault('f', p.proowner))
                    ) AS privilege
                    WHERE privilege.grantee = 0
                      AND privilege.privilege_type = 'EXECUTE'
                )
            FROM pg_proc AS p
            JOIN pg_namespace AS namespace ON namespace.oid = p.pronamespace
            JOIN pg_roles AS owner ON owner.oid = p.proowner
            CROSS JOIN runtime_logins
            WHERE namespace.nspname = 'public'
              AND p.oid = ANY(ARRAY[
                  'public.lookup_user_for_login(citext)'::regprocedure,
                  'public.purge_expired_idempotency_keys(integer)'::regprocedure,
                  'public.claim_next_queued_job(text)'::regprocedure,
                  'public.reclaim_stale_jobs(integer)'::regprocedure
              ])
            """,
            (web_login, worker_login),
        ).fetchall()

        assert len(rows) == len(expected)
        for (
            signature,
            owner,
            security_definer,
            configuration,
            web_login_execute,
            worker_login_execute,
            web_group_execute,
            worker_group_execute,
            shared_runtime_execute,
            definer_owner_execute,
            public_execute,
        ) in rows:
            function_name = signature.split(".", 1)[-1]
            assert function_name in expected
            assert owner == "bankpropensity_definer"
            assert security_definer is True
            assert "search_path=pg_catalog, public, pg_temp" in configuration
            assert (
                web_login_execute,
                worker_login_execute,
                web_group_execute,
                worker_group_execute,
                shared_runtime_execute,
                definer_owner_execute,
            ) == expected[function_name]
            assert public_execute is False, (
                f"PUBLIC must not execute SECURITY DEFINER function {signature}"
            )

        definer_attributes = admin.execute(
            "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, "
            "rolinherit, rolbypassrls "
            "FROM pg_roles WHERE rolname = 'bankpropensity_definer'"
        ).fetchone()
        assert definer_attributes == (False, False, False, False, False, False)

        forbidden_memberships = admin.execute(
            """
            SELECT
                pg_has_role(%s::name, 'bankpropensity_definer', 'MEMBER'),
                pg_has_role(%s::name, 'bankpropensity_definer', 'MEMBER'),
                pg_has_role('bankpropensity_web_runtime', 'bankpropensity_definer', 'MEMBER'),
                pg_has_role('bankpropensity_worker_runtime', 'bankpropensity_definer', 'MEMBER')
            """,
            (web_login, worker_login),
        ).fetchone()
        assert forbidden_memberships == (False, False, False, False)



def _postgres_upload_child_with_connection_drop(
    notify_pipe,
    database_url: str,
    data_root: str,
    email: str,
    password: str,
    upload_request_key: str,
    csv_payload: bytes,
) -> None:
    """Submit an upload through a web-role connection selected by application_name."""
    import io
    import os
    import traceback

    from bankpropensity.web import create_app

    app = None
    try:
        app = create_app(
            {
                "TESTING": True,
                "ENVIRONMENT": "test",
                "AUTO_MIGRATE": False,
                "CSRF_ENABLED": False,
                "SECRET_KEY": "postgres-commit-drop-session-secret-0123456789",
                "ARTIFACT_SIGNING_KEY": "postgres-commit-drop-signing-key-0123456789",
                "DATA_ROOT": data_root,
                "DATABASE_URL": database_url,
            }
        )
        db = app.extensions["db"]
        db.close()
        db._postgres_pool = None

        client = app.test_client()
        login = client.post(
            "/login",
            data={"email": email, "password": password},
        )
        if login.status_code != 302:
            raise AssertionError(f"Child login failed: HTTP {login.status_code}")
        notify_pipe.send(("request_started", os.getpid()))
        response = client.post(
            "/datasets/upload",
            data={
                "upload_request_key": upload_request_key,
                "file": (io.BytesIO(csv_payload), "postgres-commit-drop.csv"),
            },
            content_type="multipart/form-data",
        )
        notify_pipe.send(("request_response", response.status_code))
    except BaseException as exc:
        try:
            notify_pipe.send(
                ("request_error", type(exc).__name__, str(exc), traceback.format_exc())
            )
        except Exception:
            pass
    finally:
        if app is not None:
            try:
                app.extensions["db"].close()
            except Exception:
                pass
        try:
            notify_pipe.close()
        except Exception:
            pass


def test_postgres_upload_reconciles_after_process_crash_post_commit(tmp_path, monkeypatch):
    """A killed web process after COMMIT must replay one dataset and one audit row."""
    import io
    import multiprocessing

    from bankpropensity import web
    from bankpropensity.auth import hash_password
    from bankpropensity.web import create_app

    organization_id = uuid.uuid4()
    user_id = uuid.uuid4()
    suffix = uuid.uuid4().hex[:12]
    email = f"process-crash-{suffix}@example.test"
    password = "PostgresProcessCrash!2026"
    request_key = uuid.uuid4().hex
    csv_payload = (
        b"age,segment,subscribed\n"
        b"24,retail,yes\n"
        b"28,small_business,no\n"
        b"31,retail,yes\n"
        b"35,small_business,no\n"
    )
    data_root = tmp_path / "postgres-process-crash"
    process = None
    parent_pipe = None
    child_pipe = None
    app = None

    with psycopg.connect(ADMIN_DSN) as admin:
        admin.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (%s, %s, %s)",
            (organization_id, "PostgreSQL Process Crash", f"process-crash-{suffix}"),
        )
        admin.execute(
            "INSERT INTO users (id, email, password_hash, display_name) "
            "VALUES (%s, %s, %s, %s)",
            (user_id, email, hash_password(password), "Process Crash Test"),
        )
        admin.execute(
            "INSERT INTO memberships (organization_id, user_id, role) "
            "VALUES (%s, %s, 'owner')",
            (organization_id, user_id),
        )

    context = multiprocessing.get_context("spawn")
    parent_pipe, child_pipe = context.Pipe(duplex=True)
    process = context.Process(
        target=_postgres_upload_child_crash_after_commit,
        args=(
            child_pipe,
            WEB_DSN,
            str(data_root),
            email,
            password,
            request_key,
            csv_payload,
        ),
    )

    try:
        process.start()
        child_pipe.close()
        assert parent_pipe.poll(60), "Child did not reach the PostgreSQL commit boundary."
        message = parent_pipe.recv()
        assert message[0] == "dataset_committed", (
            f"Child failed before confirming the upload commit: {message!r}"
        )

        # The database has committed the dataset and audit event. Kill the process
        # before its transaction context returns to the route or sends an HTTP reply.
        process.kill()
        process.join(timeout=15)
        assert not process.is_alive()
        assert process.exitcode is not None

        app = create_app(
            {
                "TESTING": True,
                "ENVIRONMENT": "test",
                "AUTO_MIGRATE": False,
                "CSRF_ENABLED": False,
                "SECRET_KEY": "postgres-process-crash-session-secret-0123456789",
                "ARTIFACT_SIGNING_KEY": (
                    "postgres-process-crash-signing-key-0123456789"
                ),
                "DATA_ROOT": data_root,
                "DATABASE_URL": WEB_DSN,
            }
        )

        def no_automatic_jobs(_dataset_id, _frame, _profile):
            return {
                "version": 1,
                "state": "profiled",
                "profile_analysis": "completed",
                "jobs": [],
                "pending_decisions": [],
                "not_applicable": [],
                "errors": [],
            }

        monkeypatch.setattr(web, "_queue_automatic_dataset_analyses", no_automatic_jobs)
        client = app.test_client()
        login = client.post(
            "/login",
            data={"email": email, "password": password},
        )
        assert login.status_code == 302
        response = client.post(
            "/datasets/upload",
            data={
                "upload_request_key": request_key,
                "file": (io.BytesIO(csv_payload), "postgres-process-crash.csv"),
            },
            content_type="multipart/form-data",
        )
        assert response.status_code == 302
        dataset_id = response.headers["Location"].rstrip("/").split("/")[-1]

        with app.extensions["db"].transaction(
            org_id=str(organization_id), user_id=str(user_id)
        ) as session:
            dataset = session.fetchone(
                "SELECT id, upload_request_key, filename FROM datasets "
                "WHERE organization_id = ? AND created_by = ?",
                (str(organization_id), str(user_id)),
            )
            assert dataset is not None
            assert dataset["id"] == dataset_id
            assert dataset["upload_request_key"] == request_key
            assert dataset["filename"] == "postgres-process-crash.csv"
            assert session.scalar(
                "SELECT COUNT(*) FROM datasets "
                "WHERE organization_id = ? AND created_by = ?",
                (str(organization_id), str(user_id)),
            ) == 1
            assert session.scalar(
                "SELECT COUNT(*) FROM audit_events "
                "WHERE organization_id = ? AND actor_user_id = ? AND action = ?",
                (str(organization_id), str(user_id), "dataset.uploaded"),
            ) == 1
    finally:
        if process is not None and process.is_alive():
            process.kill()
            process.join(timeout=15)
        if child_pipe is not None:
            child_pipe.close()
        if parent_pipe is not None:
            parent_pipe.close()
        if app is not None:
            app.extensions["db"].close()
        with psycopg.connect(ADMIN_DSN) as admin:
            admin.execute(
                "DELETE FROM audit_events WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute(
                "DELETE FROM datasets WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute(
                "DELETE FROM memberships WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute("DELETE FROM users WHERE id = %s", (user_id,))
            admin.execute("DELETE FROM organizations WHERE id = %s", (organization_id,))

def test_postgres_worker_process_crash_reclaims_and_retries_claimed_job(
    tmp_path,
):
    """A killed worker process leaves a stale lease that a replacement can reclaim."""
    import multiprocessing

    from bankpropensity.db import Database
    from bankpropensity.jobs import claim_next_job, reclaim_stale_jobs

    organization_id = uuid.uuid4()
    user_id = uuid.uuid4()
    dataset_id = uuid.uuid4().hex
    model_run_id = uuid.uuid4().hex
    job_id = uuid.uuid4()
    suffix = uuid.uuid4().hex[:10]
    process = None
    parent_pipe = None
    child_pipe = None
    worker_db = None

    with psycopg.connect(ADMIN_DSN) as admin:
        admin.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (%s, %s, %s)",
            (organization_id, "PostgreSQL Worker Process Crash", f"worker-crash-{suffix}"),
        )
        admin.execute(
            "INSERT INTO users (id, email, password_hash, display_name) "
            "VALUES (%s, %s, %s, %s)",
            (
                user_id,
                f"worker-crash-{suffix}@example.test",
                "x" * 64,
                "Worker Process Crash Test",
            ),
        )
        admin.execute(
            "INSERT INTO memberships (organization_id, user_id, role) "
            "VALUES (%s, %s, 'owner')",
            (organization_id, user_id),
        )
        admin.execute(
            "INSERT INTO datasets "
            "(id, organization_id, created_by, filename, extension, object_key, "
            "row_count, column_count, status) "
            "VALUES (%s, %s, %s, 'worker-crash.csv', '.csv', "
            "'datasets/worker-crash.csv', 1, 1, 'ready')",
            (dataset_id, organization_id, user_id),
        )
        admin.execute(
            "INSERT INTO model_runs "
            "(id, organization_id, dataset_id, created_by, metadata, "
            "metadata_schema_version, status, created_at) "
            "VALUES (%s, %s, %s, %s, '{}', 2, 'succeeded', now())",
            (model_run_id, organization_id, dataset_id, user_id),
        )
        admin.execute(
            "INSERT INTO jobs "
            "(id, organization_id, requested_by, kind, model_run_id, status, "
            "progress, payload, result, attempt_count, max_attempts, "
            "cancel_requested, created_at) "
            "VALUES (%s, %s, %s, 'report_pdf', %s, 'queued', 0, '{}', '{}', "
            "0, 3, false, now())",
            (job_id, organization_id, user_id, model_run_id),
        )
        admin.execute(
            "INSERT INTO job_outbox "
            "(organization_id, job_id, event_type, status) "
            "VALUES (%s, %s, 'job_enqueued', 'pending')",
            (organization_id, job_id),
        )

    context = multiprocessing.get_context("spawn")
    parent_pipe, child_pipe = context.Pipe(duplex=True)
    process = context.Process(
        target=_postgres_worker_child_claim_and_block,
        args=(child_pipe, WORKER_DSN),
    )
    try:
        process.start()
        child_pipe.close()
        child_pipe = None

        assert parent_pipe.poll(60), "Worker child did not claim the PostgreSQL job."
        claimed = parent_pipe.recv()
        assert claimed == ("claimed", str(job_id), 1, "ci-killed-worker-A")

        assert parent_pipe.poll(60), "Worker did not enter report execution."
        executing = parent_pipe.recv()
        assert executing[0] == "report_started"

        with psycopg.connect(ADMIN_DSN) as admin:
            running = admin.execute(
                "SELECT status, progress, attempt_count, worker_id, heartbeat_at "
                "FROM jobs WHERE organization_id = %s AND id = %s",
                (organization_id, job_id),
            ).fetchone()
        assert running is not None
        assert running[0] == "running"
        assert running[1] == 20
        assert running[2] == 1
        assert running[3] == "ci-killed-worker-A"
        assert running[4] is not None

        # Kill the actual worker process while it is inside report generation.
        process.kill()
        process.join(timeout=15)
        assert not process.is_alive()
        assert process.exitcode is not None

        # Model an elapsed lease timeout after the process death. The reclaim
        # function itself and subsequent claim both run through the real worker role.
        with psycopg.connect(ADMIN_DSN) as admin:
            admin.execute(
                "UPDATE jobs SET heartbeat_at = now() - interval '1 hour', "
                "error_code = 'worker_timeout', "
                "error_message = 'Worker stopped responding; retrying.' "
                "WHERE organization_id = %s AND id = %s",
                (organization_id, job_id),
            )

        worker_db = Database(WORKER_DSN)
        validate_postgres_runtime_role(worker_db, worker=True)
        assert reclaim_stale_jobs(worker_db, stale_seconds=1) == 1

        replacement = claim_next_job(
            worker_db,
            worker_id="ci-replacement-worker-B",
        )
        assert replacement is not None
        assert str(replacement["id"]) == str(job_id)
        assert replacement["status"] == "running"
        assert replacement["attempt_count"] == 2
        assert replacement["worker_id"] == "ci-replacement-worker-B"

        with worker_db.transaction(
            org_id=str(organization_id), user_id=str(user_id)
        ) as session:
            current = session.fetchone(
                "SELECT status, progress, attempt_count, worker_id, "
                "error_code, error_message FROM jobs "
                "WHERE organization_id = ? AND id = ?",
                (str(organization_id), str(job_id)),
            )
            outbox = session.fetchone(
                "SELECT status FROM job_outbox "
                "WHERE organization_id = ? AND job_id = ?",
                (str(organization_id), str(job_id)),
            )
        assert current == {
            "status": "running",
            "progress": 0,
            "attempt_count": 2,
            "worker_id": "ci-replacement-worker-B",
            "error_code": None,
            "error_message": None,
        }
        assert outbox is not None and outbox["status"] == "dispatched"
    finally:
        if process is not None and process.is_alive():
            process.kill()
            process.join(timeout=15)
        if child_pipe is not None:
            child_pipe.close()
        if parent_pipe is not None:
            parent_pipe.close()
        if worker_db is not None:
            worker_db.close()
        with psycopg.connect(ADMIN_DSN) as admin:
            admin.execute(
                "DELETE FROM job_outbox WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute(
                "DELETE FROM jobs WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute(
                "DELETE FROM model_runs WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute(
                "DELETE FROM datasets WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute(
                "DELETE FROM memberships WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute("DELETE FROM users WHERE id = %s", (user_id,))
            admin.execute("DELETE FROM organizations WHERE id = %s", (organization_id,))


def test_postgres_concurrent_uploads_with_same_token_create_one_dataset(
    tmp_path, monkeypatch
):
    """Two simultaneous web uploads with one token must commit one dataset/audit row."""
    import io
    import threading
    from contextlib import contextmanager

    from bankpropensity import web
    from bankpropensity.auth import hash_password
    from bankpropensity.web import create_app

    organization_id = uuid.uuid4()
    user_id = uuid.uuid4()
    suffix = uuid.uuid4().hex[:12]
    email = f"concurrent-upload-{suffix}@example.test"
    password = "PostgresConcurrentUpload!2026"
    request_key = uuid.uuid4().hex
    csv_payload = (
        b"age,segment,subscribed\n"
        b"24,retail,yes\n"
        b"28,small_business,no\n"
        b"31,retail,yes\n"
        b"35,small_business,no\n"
    )
    data_root = tmp_path / "postgres-concurrent-upload"
    app = None
    db = None

    with psycopg.connect(ADMIN_DSN) as admin:
        admin.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (%s, %s, %s)",
            (organization_id, "PostgreSQL Concurrent Upload", f"concurrent-upload-{suffix}"),
        )
        admin.execute(
            "INSERT INTO users (id, email, password_hash, display_name) "
            "VALUES (%s, %s, %s, %s)",
            (
                user_id,
                email,
                hash_password(password),
                "Concurrent Upload Test",
            ),
        )
        admin.execute(
            "INSERT INTO memberships (organization_id, user_id, role) "
            "VALUES (%s, %s, 'owner')",
            (organization_id, user_id),
        )

    try:
        app = create_app(
            {
                "TESTING": True,
                "ENVIRONMENT": "test",
                "AUTO_MIGRATE": False,
                "CSRF_ENABLED": False,
                "SECRET_KEY": "postgres-concurrent-upload-session-secret-0123456789",
                "ARTIFACT_SIGNING_KEY": (
                    "postgres-concurrent-upload-signing-key-0123456789"
                ),
                "DATA_ROOT": data_root,
                "DATABASE_URL": WEB_DSN,
            }
        )
        db = app.extensions["db"]
        client_a = app.test_client()
        client_b = app.test_client()
        for client in (client_a, client_b):
            login = client.post(
                "/login",
                data={"email": email, "password": password},
            )
            assert login.status_code == 302

        original_transaction = db.transaction
        original_fingerprint = web._upload_request_fingerprint
        request_local = threading.local()
        initial_lookup_barrier = Barrier(2)

        def synchronized_fingerprint(*args, **kwargs):
            fingerprint = original_fingerprint(*args, **kwargs)
            request_local.upload_started = True
            request_local.initial_lookup_waited = False
            return fingerprint

        @contextmanager
        def transaction_with_initial_lookup_barrier(
            *, org_id=None, user_id=None, immediate=False
        ):
            with original_transaction(
                org_id=org_id,
                user_id=user_id,
                immediate=immediate,
            ) as session:
                yield session
            if (
                getattr(request_local, "upload_started", False)
                and not getattr(request_local, "initial_lookup_waited", False)
            ):
                request_local.initial_lookup_waited = True
                initial_lookup_barrier.wait(timeout=20)

        def no_automatic_jobs(_dataset_id, _frame, _profile):
            return {
                "version": 1,
                "state": "profiled",
                "profile_analysis": "completed",
                "jobs": [],
                "pending_decisions": [],
                "not_applicable": [],
                "errors": [],
            }

        monkeypatch.setattr(
            web,
            "_upload_request_fingerprint",
            synchronized_fingerprint,
        )
        monkeypatch.setattr(db, "transaction", transaction_with_initial_lookup_barrier)
        monkeypatch.setattr(web, "_queue_automatic_dataset_analyses", no_automatic_jobs)

        def submit(client):
            return client.post(
                "/datasets/upload",
                data={
                    "upload_request_key": request_key,
                    "file": (io.BytesIO(csv_payload), "postgres-concurrent-upload.csv"),
                },
                content_type="multipart/form-data",
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(submit, (client_a, client_b)))

        assert [response.status_code for response in responses] == [302, 302], [
            (
                response.status_code,
                response.get_data(as_text=True)[:500],
            )
            for response in responses
        ]
        destinations = {
            response.headers["Location"].rstrip("/").split("/")[-1]
            for response in responses
        }
        assert len(destinations) == 1
        dataset_id = destinations.pop()

        with original_transaction(
            org_id=str(organization_id), user_id=str(user_id)
        ) as session:
            dataset = session.fetchone(
                "SELECT id, upload_request_key, filename, status FROM datasets "
                "WHERE organization_id = ? AND created_by = ?",
                (str(organization_id), str(user_id)),
            )
            assert dataset is not None
            assert dataset["id"].strip() == dataset_id
            assert dataset["upload_request_key"] == request_key
            assert dataset["filename"] == "postgres-concurrent-upload.csv"
            assert dataset["status"] == "ready"
            assert session.scalar(
                "SELECT COUNT(*) FROM datasets "
                "WHERE organization_id = ? AND created_by = ?",
                (str(organization_id), str(user_id)),
            ) == 1
            assert session.scalar(
                "SELECT COUNT(*) FROM audit_events "
                "WHERE organization_id = ? AND actor_user_id = ? "
                "AND action = 'dataset.uploaded'",
                (str(organization_id), str(user_id)),
            ) == 1

        dataset_root = data_root / "datasets"
        dataset_directories = {
            path.name for path in dataset_root.iterdir() if path.is_dir()
        }
        assert dataset_directories == {dataset_id}
    finally:
        if db is not None:
            db.close()
        with psycopg.connect(ADMIN_DSN) as admin:
            admin.execute(
                "DELETE FROM audit_events WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute(
                "DELETE FROM datasets WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute(
                "DELETE FROM memberships WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute("DELETE FROM users WHERE id = %s", (user_id,))
            admin.execute("DELETE FROM organizations WHERE id = %s", (organization_id,))


def test_postgres_concurrent_uploads_same_token_different_payload_conflict(
    tmp_path, monkeypatch
):
    """Same-token uploads with different files must yield one winner and one 409."""
    import io
    import threading
    from contextlib import contextmanager

    from bankpropensity import web
    from bankpropensity.auth import hash_password
    from bankpropensity.web import create_app

    organization_id = uuid.uuid4()
    user_id = uuid.uuid4()
    suffix = uuid.uuid4().hex[:12]
    email = f"concurrent-conflict-{suffix}@example.test"
    password = "PostgresConcurrentConflict!2026"
    request_key = uuid.uuid4().hex
    payload_a = (
        b"age,segment,subscribed\n"
        b"24,retail,yes\n"
        b"28,small_business,no\n"
        b"31,retail,yes\n"
        b"35,small_business,no\n"
    )
    payload_b = (
        b"age,segment,subscribed\n"
        b"42,enterprise,no\n"
        b"47,retail,yes\n"
        b"51,enterprise,yes\n"
        b"58,retail,no\n"
    )
    data_root = tmp_path / "postgres-concurrent-conflict"
    app = None
    db = None

    with psycopg.connect(ADMIN_DSN) as admin:
        admin.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (%s, %s, %s)",
            (
                organization_id,
                "PostgreSQL Concurrent Upload Conflict",
                f"concurrent-conflict-{suffix}",
            ),
        )
        admin.execute(
            "INSERT INTO users (id, email, password_hash, display_name) "
            "VALUES (%s, %s, %s, %s)",
            (
                user_id,
                email,
                hash_password(password),
                "Concurrent Conflict Test",
            ),
        )
        admin.execute(
            "INSERT INTO memberships (organization_id, user_id, role) "
            "VALUES (%s, %s, 'owner')",
            (organization_id, user_id),
        )

    try:
        app = create_app(
            {
                "TESTING": True,
                "ENVIRONMENT": "test",
                "AUTO_MIGRATE": False,
                "CSRF_ENABLED": False,
                "SECRET_KEY": "postgres-concurrent-conflict-session-secret-0123456789",
                "ARTIFACT_SIGNING_KEY": (
                    "postgres-concurrent-conflict-signing-key-0123456789"
                ),
                "DATA_ROOT": data_root,
                "DATABASE_URL": WEB_DSN,
            }
        )
        db = app.extensions["db"]
        client_a = app.test_client()
        client_b = app.test_client()
        for client in (client_a, client_b):
            login = client.post(
                "/login",
                data={"email": email, "password": password},
            )
            assert login.status_code == 302

        original_transaction = db.transaction
        original_fingerprint = web._upload_request_fingerprint
        request_local = threading.local()
        initial_lookup_barrier = Barrier(2)

        def synchronized_fingerprint(*args, **kwargs):
            fingerprint = original_fingerprint(*args, **kwargs)
            request_local.upload_started = True
            request_local.initial_lookup_waited = False
            return fingerprint

        @contextmanager
        def transaction_with_initial_lookup_barrier(
            *, org_id=None, user_id=None, immediate=False
        ):
            with original_transaction(
                org_id=org_id,
                user_id=user_id,
                immediate=immediate,
            ) as session:
                yield session
            if (
                getattr(request_local, "upload_started", False)
                and not getattr(request_local, "initial_lookup_waited", False)
            ):
                request_local.initial_lookup_waited = True
                initial_lookup_barrier.wait(timeout=20)

        def no_automatic_jobs(_dataset_id, _frame, _profile):
            return {
                "version": 1,
                "state": "profiled",
                "profile_analysis": "completed",
                "jobs": [],
                "pending_decisions": [],
                "not_applicable": [],
                "errors": [],
            }

        monkeypatch.setattr(
            web,
            "_upload_request_fingerprint",
            synchronized_fingerprint,
        )
        monkeypatch.setattr(db, "transaction", transaction_with_initial_lookup_barrier)
        monkeypatch.setattr(web, "_queue_automatic_dataset_analyses", no_automatic_jobs)

        def submit(client, payload, filename):
            return client.post(
                "/datasets/upload",
                data={
                    "upload_request_key": request_key,
                    "file": (io.BytesIO(payload), filename),
                },
                content_type="multipart/form-data",
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(
                pool.map(
                    lambda item: submit(*item),
                    (
                        (client_a, payload_a, "concurrent-winner-a.csv"),
                        (client_b, payload_b, "concurrent-winner-b.csv"),
                    ),
                )
            )

        statuses = sorted(response.status_code for response in responses)
        assert statuses == [302, 409], [
            (
                response.status_code,
                response.get_data(as_text=True)[:500],
            )
            for response in responses
        ]
        winner = next(response for response in responses if response.status_code == 302)
        winner_id = winner.headers["Location"].rstrip("/").split("/")[-1]

        with original_transaction(
            org_id=str(organization_id), user_id=str(user_id)
        ) as session:
            dataset = session.fetchone(
                "SELECT id, upload_request_key, filename, status "
                "FROM datasets WHERE organization_id = ? AND created_by = ?",
                (str(organization_id), str(user_id)),
            )
            assert dataset is not None
            assert dataset["id"].strip() == winner_id
            assert dataset["upload_request_key"] == request_key
            assert dataset["filename"] in {
                "concurrent-winner-a.csv",
                "concurrent-winner-b.csv",
            }
            assert dataset["status"] == "ready"
            assert session.scalar(
                "SELECT COUNT(*) FROM datasets "
                "WHERE organization_id = ? AND created_by = ?",
                (str(organization_id), str(user_id)),
            ) == 1
            assert session.scalar(
                "SELECT COUNT(*) FROM audit_events "
                "WHERE organization_id = ? AND actor_user_id = ? "
                "AND action = 'dataset.uploaded'",
                (str(organization_id), str(user_id)),
            ) == 1

        dataset_root = data_root / "datasets"
        dataset_directories = {
            path.name for path in dataset_root.iterdir() if path.is_dir()
        }
        assert dataset_directories == {winner_id}
    finally:
        if db is not None:
            db.close()
        with psycopg.connect(ADMIN_DSN) as admin:
            admin.execute(
                "DELETE FROM audit_events WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute(
                "DELETE FROM datasets WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute(
                "DELETE FROM memberships WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute("DELETE FROM users WHERE id = %s", (user_id,))
            admin.execute("DELETE FROM organizations WHERE id = %s", (organization_id,))


def test_postgres_upload_reconciles_when_connection_drops_during_commit(
    tmp_path, monkeypatch
):
    """Terminate PostgreSQL's backend while COMMIT is executing a deferred trigger."""
    import multiprocessing
    import time
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    from bankpropensity.auth import hash_password

    organization_id = uuid.uuid4()
    user_id = uuid.uuid4()
    suffix = uuid.uuid4().hex[:12]
    email = f"commit-drop-{suffix}@example.test"
    password = "PostgresCommitDrop!2026"
    request_key = uuid.uuid4().hex
    application_name = f"bp-commit-drop-{suffix}"
    csv_payload = (
        b"age,segment,subscribed\n"
        b"24,retail,yes\n"
        b"28,small_business,no\n"
        b"31,retail,yes\n"
        b"35,small_business,no\n"
    )
    data_root = tmp_path / "postgres-commit-drop"
    function_name = f"ci_commit_delay_{suffix}"
    trigger_name = f"ci_commit_delay_trigger_{suffix}"
    process = None
    parent_pipe = None
    child_pipe = None
    admin = None
    trigger_created = False
    terminated_backend = None

    with psycopg.connect(ADMIN_DSN) as setup:
        setup.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (%s, %s, %s)",
            (organization_id, "PostgreSQL Commit Disconnect", f"commit-drop-{suffix}"),
        )
        setup.execute(
            "INSERT INTO users (id, email, password_hash, display_name) "
            "VALUES (%s, %s, %s, %s)",
            (user_id, email, hash_password(password), "Commit Disconnect Test"),
        )
        setup.execute(
            "INSERT INTO memberships (organization_id, user_id, role) "
            "VALUES (%s, %s, 'owner')",
            (organization_id, user_id),
        )
        setup.execute(
            f"CREATE FUNCTION public.{function_name}() RETURNS trigger "
            "LANGUAGE plpgsql AS $body$ BEGIN "
            "PERFORM pg_sleep(20); RETURN NULL; END $body$"
        )
        setup.execute(
            f"CREATE CONSTRAINT TRIGGER {trigger_name} "
            "AFTER INSERT ON public.datasets DEFERRABLE INITIALLY DEFERRED "
            f"FOR EACH ROW EXECUTE FUNCTION public.{function_name}()"
        )
        trigger_created = True

    # Retain verified TLS parameters and add a unique PostgreSQL session label.
    parts = urlsplit(WEB_DSN)
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key != "application_name"
    ]
    query.append(("application_name", application_name))
    child_dsn = urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)
    )

    context = multiprocessing.get_context("spawn")
    parent_pipe, child_pipe = context.Pipe(duplex=True)
    process = context.Process(
        target=_postgres_upload_child_with_connection_drop,
        args=(
            child_pipe,
            child_dsn,
            str(data_root),
            email,
            password,
            request_key,
            csv_payload,
        ),
    )

    try:
        admin = psycopg.connect(ADMIN_DSN, autocommit=True)
        process.start()
        child_pipe.close()
        child_pipe = None
        assert parent_pipe.poll(60), "Child did not start the upload request."
        started = parent_pipe.recv()
        assert started[0] == "request_started", (
            f"Child failed before starting upload: {started!r}"
        )

        # A deferred constraint trigger sleeps inside COMMIT. Observe that exact
        # backend statement and terminate it, forcing a real TCP disconnect while
        # the server is still processing the commit.
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            active_commit = admin.execute(
                "SELECT pid FROM pg_stat_activity "
                "WHERE application_name = %s AND state = 'active' "
                "AND query ~* '^\\s*COMMIT' LIMIT 1",
                (application_name,),
            ).fetchone()
            if active_commit is not None:
                terminated_backend = int(active_commit[0])
                break
            if parent_pipe.poll(0.1):
                early = parent_pipe.recv()
                raise AssertionError(
                    f"Upload finished before reaching COMMIT: {early!r}"
                )
            if not process.is_alive():
                raise AssertionError(
                    f"Upload child exited before COMMIT; exit={process.exitcode}"
                )
        assert terminated_backend is not None, (
            "No active COMMIT statement was observed for the upload connection."
        )
        terminated = admin.execute(
            "SELECT pg_terminate_backend(%s)",
            (terminated_backend,),
        ).fetchone()[0]
        assert terminated is True

        assert parent_pipe.poll(30), (
            "Web process did not receive/report the commit connection loss."
        )
        outcome = parent_pipe.recv()
        if outcome[0] == "request_error":
            assert outcome[1] in {
                "DatabaseUnavailableError",
                "OperationalError",
                "InterfaceError",
            }, f"Unexpected upload failure after COMMIT disconnect: {outcome!r}"
        else:
            assert outcome == ("request_response", 503), (
                "A commit disconnect must fail closed with HTTP 503: "
                f"{outcome!r}"
            )

        process.join(timeout=20)
        assert not process.is_alive()
        assert process.exitcode == 0

        counts = admin.execute(
            "SELECT "
            "(SELECT COUNT(*) FROM datasets "
            " WHERE organization_id = %s AND created_by = %s "
            " AND upload_request_key = %s), "
            "(SELECT COUNT(*) FROM audit_events "
            " WHERE organization_id = %s AND actor_user_id = %s "
            " AND action = 'dataset.uploaded')",
            (organization_id, user_id, request_key, organization_id, user_id),
        ).fetchone()
        assert counts == (0, 0)

        dataset_root = data_root / "datasets"
        assert not dataset_root.exists() or not list(dataset_root.iterdir())

    finally:
        if process is not None and process.is_alive():
            process.kill()
            process.join(timeout=15)
        if child_pipe is not None:
            child_pipe.close()
        if parent_pipe is not None:
            parent_pipe.close()
        if admin is not None:
            if trigger_created:
                admin.execute(
                    f"DROP TRIGGER IF EXISTS {trigger_name} ON public.datasets"
                )
                admin.execute(
                    f"DROP FUNCTION IF EXISTS public.{function_name}()"
                )
            admin.execute(
                "DELETE FROM audit_events WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute(
                "DELETE FROM datasets WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute(
                "DELETE FROM memberships WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute("DELETE FROM users WHERE id = %s", (user_id,))
            admin.execute("DELETE FROM organizations WHERE id = %s", (organization_id,))
            admin.close()
        elif trigger_created:
            with psycopg.connect(ADMIN_DSN) as cleanup:
                cleanup.execute(
                    f"DROP TRIGGER IF EXISTS {trigger_name} ON public.datasets"
                )
                cleanup.execute(
                    f"DROP FUNCTION IF EXISTS public.{function_name}()"
                )
                cleanup.execute(
                    "DELETE FROM audit_events WHERE organization_id = %s",
                    (organization_id,),
                )
                cleanup.execute(
                    "DELETE FROM datasets WHERE organization_id = %s",
                    (organization_id,),
                )
                cleanup.execute(
                    "DELETE FROM memberships WHERE organization_id = %s",
                    (organization_id,),
                )
                cleanup.execute("DELETE FROM users WHERE id = %s", (user_id,))
                cleanup.execute(
                    "DELETE FROM organizations WHERE id = %s",
                    (organization_id,),
                )


def test_postgres_dataset_upload_reconciles_after_commit_acknowledgement_loss(
    tmp_path, monkeypatch
):
    """Exercise upload reconciliation after a real PostgreSQL COMMIT returns."""
    import io
    import re
    from contextlib import contextmanager

    from bankpropensity import web
    from bankpropensity.auth import hash_password
    from bankpropensity.web import create_app

    organization_id = uuid.uuid4()
    user_id = uuid.uuid4()
    suffix = uuid.uuid4().hex[:12]
    email = f"commit-recovery-{suffix}@example.test"
    password = "PostgresCommitRecovery!2026"

    with psycopg.connect(ADMIN_DSN) as admin:
        admin.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (%s, %s, %s)",
            (organization_id, "PostgreSQL Commit Recovery", f"commit-recovery-{suffix}"),
        )
        admin.execute(
            "INSERT INTO users (id, email, password_hash, display_name) "
            "VALUES (%s, %s, %s, %s)",
            (user_id, email, hash_password(password), "Commit Recovery Test"),
        )
        admin.execute(
            "INSERT INTO memberships (organization_id, user_id, role) "
            "VALUES (%s, %s, 'owner')",
            (organization_id, user_id),
        )

    app = create_app(
        {
            "TESTING": True,
            "ENVIRONMENT": "test",
            "AUTO_MIGRATE": False,
            "CSRF_ENABLED": False,
            "SECRET_KEY": "postgres-commit-recovery-session-secret-0123456789",
            "ARTIFACT_SIGNING_KEY": "postgres-commit-recovery-signing-key-0123456789",
            "DATA_ROOT": tmp_path,
            "DATABASE_URL": WEB_DSN,
        }
    )
    db = app.extensions["db"]
    client = app.test_client()
    original_transaction = db.transaction
    lost_acknowledgements = 0

    try:
        login = client.post(
            "/login",
            data={"email": email, "password": password},
        )
        assert login.status_code == 302

        upload_form = client.get("/datasets/upload").get_data(as_text=True)
        match = re.search(
            r'name="upload_request_key"\s+value="([a-f0-9]{32})"',
            upload_form,
        )
        assert match is not None
        form_request_key = match.group(1)

        def transaction_with_lost_post_commit_ack(
            *, org_id=None, user_id=None, immediate=False
        ):
            @contextmanager
            def transaction_context():
                nonlocal lost_acknowledgements
                with original_transaction(
                    org_id=org_id,
                    user_id=user_id,
                    immediate=immediate,
                ) as session:
                    yield session
                if immediate:
                    # The PostgreSQL transaction has committed. Raise only after
                    # the context manager returns, simulating a lost commit response.
                    lost_acknowledgements += 1
                    raise RuntimeError("simulated PostgreSQL commit acknowledgement loss")

            return transaction_context()

        def no_automatic_jobs(_dataset_id, _frame, _profile):
            return {
                "version": 1,
                "state": "profiled",
                "profile_analysis": "completed",
                "jobs": [],
                "pending_decisions": [],
                "not_applicable": [],
                "errors": [],
            }

        monkeypatch.setattr(db, "transaction", transaction_with_lost_post_commit_ack)
        monkeypatch.setattr(web, "_queue_automatic_dataset_analyses", no_automatic_jobs)
        csv_payload = (
            b"age,segment,subscribed\n"
            b"24,retail,yes\n"
            b"28,small_business,no\n"
            b"31,retail,yes\n"
            b"35,small_business,no\n"
        )
        response = client.post(
            "/datasets/upload",
            data={
                "upload_request_key": form_request_key,
                "file": (io.BytesIO(csv_payload), "postgres-commit-recovery.csv"),
            },
            content_type="multipart/form-data",
        )

        assert lost_acknowledgements == 1
        assert response.status_code == 302
        dataset_id = response.headers["Location"].rstrip("/").split("/")[-1]
        with original_transaction(
            org_id=str(organization_id), user_id=str(user_id)
        ) as session:
            dataset = session.fetchone(
                "SELECT id, upload_request_key, filename FROM datasets "
                "WHERE organization_id = ? AND created_by = ?",
                (str(organization_id), str(user_id)),
            )
            assert dataset is not None
            assert dataset["id"] == dataset_id
            assert dataset["upload_request_key"] == form_request_key
            assert dataset["filename"] == "postgres-commit-recovery.csv"
            assert session.scalar(
                "SELECT COUNT(*) FROM datasets "
                "WHERE organization_id = ? AND created_by = ?",
                (str(organization_id), str(user_id)),
            ) == 1
            assert session.scalar(
                "SELECT COUNT(*) FROM audit_events "
                "WHERE organization_id = ? AND actor_user_id = ? AND action = ?",
                (str(organization_id), str(user_id), "dataset.uploaded"),
            ) == 1
    finally:
        db.close()
        with psycopg.connect(ADMIN_DSN) as admin:
            admin.execute(
                "DELETE FROM audit_events WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute(
                "DELETE FROM datasets WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute(
                "DELETE FROM memberships WHERE organization_id = %s",
                (organization_id,),
            )
            admin.execute("DELETE FROM users WHERE id = %s", (user_id,))
            admin.execute("DELETE FROM organizations WHERE id = %s", (organization_id,))



def test_postgres_monitor_identity_is_tenant_scoped_and_least_privilege():
    organization_id = uuid.uuid4()
    suffix = uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_DSN) as admin:
        admin.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (%s, %s, %s)",
            (organization_id, "Monitor CI Tenant", f"monitor-ci-{suffix}"),
        )

    monitor_db = Database(MONITOR_DSN)
    try:
        validate_postgres_monitor_role(monitor_db)
        with monitor_db.transaction(org_id=str(organization_id)) as session:
            assert session.fetchall("SELECT id FROM datasets") == []
            assert session.fetchall("SELECT id FROM model_runs") == []
            assert session.fetchall("SELECT id FROM model_registry_versions") == []
            assert session.fetchall("SELECT id FROM model_drift_alert_outbox") == []
            record_audit_event(
                session,
                organization_id=str(organization_id),
                actor_user_id=None,
                action=f"ci.monitor.audit.{suffix}",
                resource_type="monitor_test",
                outcome="success",
            )

        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with monitor_db.transaction(org_id=str(organization_id)) as session:
                session.fetchall("SELECT id FROM audit_events")

        for table in (
            "organizations",
            "memberships",
            "users",
            "jobs",
            "job_outbox",
            "idempotency_keys",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with monitor_db.transaction(org_id=str(organization_id)) as session:
                    session.fetchall(f"SELECT * FROM {table} LIMIT 1")
    finally:
        monitor_db.close()

    with psycopg.connect(ADMIN_DSN) as admin:
        row = admin.execute(
            "SELECT action, organization_id FROM audit_events WHERE action = %s",
            (f"ci.monitor.audit.{suffix}",),
        ).fetchone()
        assert row == (f"ci.monitor.audit.{suffix}", organization_id)
