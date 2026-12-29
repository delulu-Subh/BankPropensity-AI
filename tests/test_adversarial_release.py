"""Adversarial multi-tenant and concurrency regression tests."""

from __future__ import annotations

# isort: skip_file

import json
import pathlib
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from bankpropensity.auth import create_organization, provision_user
from bankpropensity.db import utcnow_iso
from bankpropensity.jobs import (
    IdempotencyConflictError,
    JobLeaseLostError,
    _execute_job_inner,
    _update_job_progress,
    claim_next_job,
    enqueue_job,
    reclaim_stale_jobs,
)
from bankpropensity.web import create_app

PASSWORD = "Adversarial!ReleasePassword2026"


def _workspace(tmp_path: pathlib.Path):
    app = create_app(
        {
            "TESTING": True,
            "ENVIRONMENT": "test",
            "CSRF_ENABLED": False,
            "SECRET_KEY": "adversarial-release-session-secret-0123456789",
            "ARTIFACT_SIGNING_KEY": "adversarial-release-signing-secret-0123456789",
            "DATA_ROOT": tmp_path,
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'adversarial.sqlite3').as_posix()}",
        }
    )
    db = app.extensions["db"]
    org = create_organization(db, name="Adversarial QA Org", slug="adversarial-qa-org")
    user = provision_user(
        db,
        organization_id=org["id"],
        email="owner@adversarial-qa.test",
        password=PASSWORD,
        display_name="QA Owner",
        role="owner",
    )
    dataset_id = uuid.uuid4().hex
    with db.transaction(org_id=org["id"], user_id=user["id"], immediate=True) as session:
        session.execute(
            "INSERT INTO datasets "
            "(id, organization_id, created_by, filename, extension, object_key, "
            "metadata, metadata_schema_version, row_count, column_count, size_bytes, "
            "status, created_at) VALUES (?, ?, ?, ?, '.csv', ?, '{}', 2, 8, 2, 120, 'ready', ?)",
            (
                dataset_id,
                org["id"],
                user["id"],
                "adversarial.csv",
                f"datasets/{dataset_id}/data.csv",
                utcnow_iso(),
            ),
        )
    return app, db, org, user, dataset_id


def _login(client, email: str):
    response = client.post("/login", data={"email": email, "password": PASSWORD})
    assert response.status_code == 302


def test_cross_tenant_model_job_api_cancel_and_export_ids_return_404(tmp_path):
    app, db, org_a, user_a, dataset_id = _workspace(tmp_path)
    org_b = create_organization(db, name="Adversarial Tenant B", slug="adversarial-tenant-b")
    provision_user(
        db,
        organization_id=org_b["id"],
        email="owner-b@adversarial-qa.test",
        password=PASSWORD,
        display_name="Tenant B Owner",
        role="owner",
    )

    model_id = uuid.uuid4().hex
    with db.transaction(org_id=org_a["id"], user_id=user_a["id"], immediate=True) as session:
        session.execute(
            "INSERT INTO model_runs "
            "(id, organization_id, dataset_id, created_by, metadata, "
            "metadata_schema_version, status, created_at) "
            "VALUES (?, ?, ?, ?, '{}', 2, 'succeeded', ?)",
            (model_id, org_a["id"], dataset_id, user_a["id"], utcnow_iso()),
        )

    export_id = uuid.uuid4().hex
    job = enqueue_job(
        db,
        organization_id=org_a["id"],
        requested_by=user_a["id"],
        kind="train",
        dataset_id=dataset_id,
        payload={"target_column": "subscribed"},
    )
    with db.transaction(org_id=org_a["id"], user_id=user_a["id"], immediate=True) as session:
        session.execute(
            "UPDATE jobs SET status = 'succeeded', result = ? "
            "WHERE organization_id = ? AND id = ?",
            (
                json.dumps(
                    {
                        "export_id": export_id,
                        "extension": ".csv",
                        "download_name": "tenant-a-private.csv",
                    }
                ),
                org_a["id"],
                job["id"],
            ),
        )

    tenant_b = app.test_client()
    _login(tenant_b, "owner-b@adversarial-qa.test")

    for response in (
        tenant_b.get(f"/models/{model_id}"),
        tenant_b.get(f"/models/{model_id}/predict"),
        tenant_b.get(f"/models/{model_id}/metrics.xlsx"),
        tenant_b.post(f"/models/{model_id}/delete"),
        tenant_b.get(f"/jobs/{job['id']}"),
        tenant_b.get(f"/api/v1/jobs/{job['id']}"),
        tenant_b.post(f"/jobs/{job['id']}/cancel"),
        tenant_b.get(f"/exports/{export_id}"),
    ):
        assert response.status_code == 404

    datasets = tenant_b.get("/api/v1/datasets").get_json()["items"]
    models = tenant_b.get("/api/v1/models").get_json()["items"]
    assert all(row["id"] != dataset_id for row in datasets)
    assert all(row["id"] != model_id for row in models)

    with db.transaction(org_id=org_a["id"]) as session:
        model = session.fetchone(
            "SELECT status FROM model_runs WHERE organization_id = ? AND id = ?",
            (org_a["id"], model_id),
        )
        stored_job = session.fetchone(
            "SELECT status, result FROM jobs WHERE organization_id = ? AND id = ?",
            (org_a["id"], job["id"]),
        )
    assert model["status"] == "succeeded"
    assert stored_job["status"] == "succeeded"
    assert json.loads(stored_job["result"])["export_id"] == export_id


def test_concurrent_identical_idempotency_key_creates_one_job_and_outbox(tmp_path):
    _app, db, org, user, dataset_id = _workspace(tmp_path)
    count = 10
    barrier = Barrier(count)

    def submit(_index: int):
        barrier.wait(timeout=10)
        return enqueue_job(
            db,
            organization_id=org["id"],
            requested_by=user["id"],
            kind="train",
            dataset_id=dataset_id,
            payload={"target_column": "subscribed", "test_size": 0.2},
            idempotency_key="same-key-concurrent-submit-001",
        )

    with ThreadPoolExecutor(max_workers=count) as pool:
        results = list(pool.map(submit, range(count)))

    assert len({row["id"] for row in results}) == 1
    assert sum(not row["deduplicated"] for row in results) == 1
    assert sum(bool(row["deduplicated"]) for row in results) == count - 1

    with db.transaction(org_id=org["id"]) as session:
        assert session.scalar(
            "SELECT COUNT(*) FROM jobs WHERE organization_id = ?",
            (org["id"],),
        ) == 1
        assert session.scalar(
            "SELECT COUNT(*) FROM job_outbox WHERE organization_id = ?",
            (org["id"],),
        ) == 1
        assert session.scalar(
            "SELECT COUNT(*) FROM idempotency_keys "
            "WHERE organization_id = ? AND idempotency_key = ?",
            (org["id"], "same-key-concurrent-submit-001"),
        ) == 1


def test_concurrent_same_key_with_different_payloads_only_one_request_wins(tmp_path):
    _app, db, org, user, dataset_id = _workspace(tmp_path)
    count = 8
    barrier = Barrier(count)

    def submit(index: int):
        barrier.wait(timeout=10)
        try:
            return enqueue_job(
                db,
                organization_id=org["id"],
                requested_by=user["id"],
                kind="train",
                dataset_id=dataset_id,
                payload={"target_column": f"target_{index}"},
                idempotency_key="conflicting-key-concurrent-submit-001",
            )
        except IdempotencyConflictError:
            return None

    with ThreadPoolExecutor(max_workers=count) as pool:
        results = list(pool.map(submit, range(count)))

    winners = [row for row in results if row is not None]
    assert len(winners) == 1
    with db.transaction(org_id=org["id"]) as session:
        assert session.scalar(
            "SELECT COUNT(*) FROM jobs WHERE organization_id = ?",
            (org["id"],),
        ) == 1
        assert session.scalar(
            "SELECT COUNT(*) FROM job_outbox WHERE organization_id = ?",
            (org["id"],),
        ) == 1


def test_concurrent_workers_never_claim_the_same_job(tmp_path):
    _app, db, org, user, dataset_id = _workspace(tmp_path)
    worker_count = 12
    for index in range(worker_count):
        enqueue_job(
            db,
            organization_id=org["id"],
            requested_by=user["id"],
            kind="train",
            dataset_id=dataset_id,
            payload={"target_column": "subscribed", "run": index},
            idempotency_key=f"worker-claim-{index:02d}",
        )

    barrier = Barrier(worker_count)

    def claim(index: int):
        barrier.wait(timeout=10)
        return claim_next_job(db, worker_id=f"qa-worker-{index}")

    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        claimed = list(pool.map(claim, range(worker_count)))

    job_ids = [row["id"] for row in claimed if row is not None]
    assert len(job_ids) == worker_count
    assert len(set(job_ids)) == worker_count
    assert {row["status"] for row in claimed if row is not None} == {"running"}

    with db.transaction(org_id=org["id"]) as session:
        assert session.scalar(
            "SELECT COUNT(*) FROM jobs WHERE organization_id = ? AND status = 'running'",
            (org["id"],),
        ) == worker_count
        assert session.scalar(
            "SELECT COUNT(*) FROM job_outbox WHERE organization_id = ? AND status = 'dispatched'",
            (org["id"],),
        ) == worker_count



def test_enqueue_job_rolls_back_job_outbox_and_idempotency_on_audit_failure(
    tmp_path, monkeypatch
):
    """A failed audit write must roll back every row from the enqueue transaction."""
    import bankpropensity.jobs as jobs_module

    _app, db, organization, user, dataset_id = _workspace(tmp_path)

    def fail_audit_write(*_args, **_kwargs):
        raise RuntimeError("simulated audit storage failure")

    monkeypatch.setattr(jobs_module, "record_audit_event", fail_audit_write)

    with pytest.raises(RuntimeError, match="simulated audit storage failure"):
        enqueue_job(
            db,
            organization_id=organization["id"],
            requested_by=user["id"],
            kind="train",
            dataset_id=dataset_id,
            payload={"target_column": "subscribed"},
            idempotency_key="rollback-audit-failure-001",
        )

    with db.transaction(org_id=organization["id"], user_id=user["id"]) as session:
        assert session.scalar(
            "SELECT COUNT(*) FROM jobs WHERE organization_id = ?",
            (organization["id"],),
        ) == 0
        assert session.scalar(
            "SELECT COUNT(*) FROM job_outbox WHERE organization_id = ?",
            (organization["id"],),
        ) == 0
        assert session.scalar(
            "SELECT COUNT(*) FROM idempotency_keys "
            "WHERE organization_id = ? AND idempotency_key = ?",
            (organization["id"], "rollback-audit-failure-001"),
        ) == 0


@pytest.mark.parametrize("late_failure", [False, True])
def test_expired_worker_cannot_overwrite_reclaimed_jobs_terminal_state(
    tmp_path, monkeypatch, late_failure
):
    """A's delayed success or failure must not overwrite B's reclaimed lease."""
    import bankpropensity.jobs as jobs_module

    _app, db, org, user, dataset_id = _workspace(tmp_path)
    model_run_id = uuid.uuid4().hex
    with db.transaction(org_id=org["id"], user_id=user["id"], immediate=True) as session:
        session.execute(
            "INSERT INTO model_runs "
            "(id, organization_id, dataset_id, created_by, metadata, "
            "metadata_schema_version, status, created_at) "
            "VALUES (?, ?, ?, ?, '{}', 2, 'succeeded', ?)",
            (model_run_id, org["id"], dataset_id, user["id"], utcnow_iso()),
        )
    queued = enqueue_job(
        db,
        organization_id=org["id"],
        requested_by=user["id"],
        kind="report_pdf",
        model_run_id=model_run_id,
        payload={},
    )
    worker_a = claim_next_job(db, worker_id="worker-A")
    assert worker_a is not None
    assert worker_a["id"] == queued["id"]

    class FakeStore:
        def __init__(self):
            self.saved_exports = set()
            self.deleted_exports = []

        def load_model(self, *_args, **_kwargs):
            return {"model": "placeholder"}

        def model_metadata(self, *_args, **_kwargs):
            return {"report": "placeholder"}

        def save_export(self, export_id, extension, _data):
            self.saved_exports.add((export_id, extension))

        def delete_export_file(self, export_id, extension):
            self.deleted_exports.append((export_id, extension))
            self.saved_exports.discard((export_id, extension))

    store = FakeStore()
    worker_b_claims = []
    heartbeat_snapshot = []

    def delayed_report(_metadata, _bundle):
        # Simulate A being paused long enough for its lease to expire. B reclaims
        # the same job while A is still executing its report generation.
        stale = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        with db.transaction(org_id=org["id"], immediate=True) as session:
            session.execute(
                "UPDATE jobs SET heartbeat_at = ? WHERE organization_id = ? AND id = ?",
                (stale, org["id"], queued["id"]),
            )
        assert reclaim_stale_jobs(db, stale_seconds=1) == 1
        # Deliberately reuse A's identifier: the attempt generation, not the
        # process label, must distinguish the old and reclaimed leases.
        worker_b = claim_next_job(db, worker_id="worker-A")
        assert worker_b is not None
        assert worker_b["id"] == queued["id"]
        worker_b_claims.append(worker_b)

        heartbeat_snapshot.append(utcnow_iso())
        with db.transaction(org_id=org["id"], immediate=True) as session:
            session.execute(
                "UPDATE jobs SET heartbeat_at = ?, progress = 35 "
                "WHERE organization_id = ? AND id = ?",
                (heartbeat_snapshot[0], org["id"], queued["id"]),
            )

        class OneHeartbeat:
            calls = 0

            def wait(self, _interval):
                self.calls += 1
                return self.calls > 1

        monkeypatch.setattr(jobs_module, "write_worker_heartbeat", lambda: None)
        jobs_module._heartbeat_loop(
            db,
            organization_id=org["id"],
            job_id=queued["id"],
            worker_id="worker-A",
            attempt_count=int(worker_a["attempt_count"]),
            stop_event=OneHeartbeat(),
        )
        with pytest.raises(JobLeaseLostError):
            _update_job_progress(
                db,
                organization_id=org["id"],
                job_id=queued["id"],
                worker_id="worker-A",
                attempt_count=int(worker_a["attempt_count"]),
                progress=99,
            )

        if late_failure:
            raise RuntimeError("late report failure from worker A")
        return b"late report from worker A"

    monkeypatch.setattr(jobs_module, "build_decision_report", delayed_report)

    result = _execute_job_inner(db, store, worker_a)

    assert result == {"status": "lease_lost"}
    assert worker_b_claims[0]["worker_id"] == "worker-A"
    assert worker_b_claims[0]["attempt_count"] == worker_a["attempt_count"] + 1
    assert len(store.deleted_exports) == (0 if late_failure else 1)
    assert store.saved_exports == set()

    with db.transaction(org_id=org["id"]) as session:
        current = session.fetchone(
            "SELECT status, worker_id, attempt_count, heartbeat_at, progress, result, "
            "error_code, error_message FROM jobs "
            "WHERE organization_id = ? AND id = ?",
            (org["id"], queued["id"]),
        )
    assert current["status"] == "running"
    assert current["worker_id"] == "worker-A"
    assert current["attempt_count"] == worker_b_claims[0]["attempt_count"]
    assert current["heartbeat_at"] == heartbeat_snapshot[0]
    assert current["progress"] == 35
    assert json.loads(current["result"] or "{}") == {}
    assert current["error_code"] is None
    assert current["error_message"] is None
