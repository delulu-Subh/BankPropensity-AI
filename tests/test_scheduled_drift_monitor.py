"""Tests for tenant-scoped scheduled drift and delayed-outcome monitoring."""

from __future__ import annotations

import json

import pandas as pd
import pytest

import scripts.run_scheduled_drift_monitor as scheduled
from bankpropensity.auth import create_organization, provision_user
from bankpropensity.db import utcnow_iso
from bankpropensity.web import create_app


class _StorageStub:
    def __init__(self):
        self.frames = [
            pd.DataFrame({"age": [20, 30, 40], "balance": [100, 200, 300]}),
            pd.DataFrame({
                "age": [20, 30, 40],
                "balance": [100, 200, 300],
                "outcome": ["no", "yes", "no"],
            }),
        ]
        self.load_calls = 0

    def load_model(self, model_run_id, *, organization_id, require_signature):
        assert model_run_id == "a" * 32
        assert organization_id
        assert require_signature is True
        return {"model_run_id": model_run_id}

    def load_dataset(self, dataset_id):
        frame = self.frames[min(self.load_calls, len(self.frames) - 1)]
        self.load_calls += 1
        return frame.copy()


def _seed_org_and_production_model(tmp_path):
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "scheduled-drift-test-secret-at-least-32-characters",
        "ARTIFACT_SIGNING_KEY": "scheduled-drift-signing-key-at-least-32-characters",
        "DATA_ROOT": tmp_path,
        "DATABASE_URL": f"sqlite:///{(tmp_path / 'scheduled-drift.db').as_posix()}",
    })
    db = app.extensions["db"]
    org = create_organization(db, name="Drift Org", slug="drift-org")
    user = provision_user(
        db,
        organization_id=org["id"],
        email="drift-owner@example.test",
        password="DriftOwner!12345",
        display_name="Drift Owner",
        role="owner",
    )
    now = utcnow_iso()
    dataset_id = "b" * 32
    run_id = "a" * 32
    registry_id = "c" * 32
    with db.transaction(org_id=org["id"], user_id=user["id"], immediate=True) as session:
        session.execute(
            "INSERT INTO datasets "
            "(id, organization_id, created_by, filename, extension, object_key, metadata, "
            "metadata_schema_version, row_count, column_count, "
            "size_bytes, sha256, status, created_at) "
            "VALUES (?, ?, ?, 'training.csv', '.csv', ?, '{}', 2, 100, 2, 1000, ?, 'ready', ?)",
            (
                dataset_id, org["id"], user["id"],
                f"org/{org['id']}/datasets/{dataset_id}.csv", "d" * 64, now,
            ),
        )
        session.execute(
            "INSERT INTO model_runs "
            "(id, organization_id, dataset_id, created_by, champion_name, target_column, "
            "positive_label, object_key, artifact_sha256, metadata, metadata_schema_version, "
            "status, created_at, completed_at) "
            "VALUES (?, ?, ?, ?, 'Logistic Regression', 'outcome', 'yes', ?, ?, "
            "?, 2, 'succeeded', ?, ?)",
            (
                run_id, org["id"], dataset_id, user["id"],
                f"org/{org['id']}/models/{run_id}.joblib",
                "e" * 64,
                json.dumps({"task_type": "binary_classification"}),
                now,
                now,
            ),
        )
        session.execute(
            "INSERT INTO model_registry_versions "
            "(id, organization_id, registry_key, model_run_id, version, lifecycle_state, "
            "created_by, notes, created_at, promoted_by, promoted_at, updated_at) "
            "VALUES (?, ?, ?, ?, 1, 'production', ?, 'Approved production version', ?, ?, ?, ?)",
            (
                registry_id, org["id"], "f" * 64, run_id, user["id"],
                "2025-01-01T00:00:00+00:00", user["id"], "2025-01-01T00:00:00+00:00",
                "2025-01-01T00:00:00+00:00",
            ),
        )
        session.execute(
            "INSERT INTO datasets "
            "(id, organization_id, created_by, filename, extension, object_key, metadata, "
            "metadata_schema_version, row_count, column_count, "
            "size_bytes, sha256, status, created_at) "
            "VALUES (?, ?, ?, 'recent.csv', '.csv', ?, '{}', 2, 3, 2, 100, ?, 'ready', ?)",
            (
                "9" * 32, org["id"], user["id"],
                f"org/{org['id']}/datasets/{'9' * 32}.csv", "1" * 64, now,
            ),
        )
    return app, org, user


def test_scheduled_drift_monitor_records_alerts_and_rechecks_matured_outcomes(
    tmp_path, monkeypatch
):
    application, org, _user = _seed_org_and_production_model(tmp_path)
    db = application.extensions["db"]
    storage = _StorageStub()

    def fake_analyze(bundle, frame):
        labels = "outcome" in frame.columns
        return {
            "drift": {
                "status": "high_drift_signal" if not labels else "moderate_drift_signal",
                "summary": {"features_compared": 2},
            },
            "performance": {"labels_available": labels},
        }

    monkeypatch.setattr(scheduled, "analyze_model_drift", fake_analyze)
    first = scheduled.run_scheduled_drift_monitor(
        db, storage, organization_id=org["id"], max_pairs=10
    )
    assert first["pairs_processed"] == 1
    assert first["alerts_recorded"] == 1
    assert first["alerts"][0]["labels_available"] is False

    second = scheduled.run_scheduled_drift_monitor(
        db, storage, organization_id=org["id"], max_pairs=10
    )
    assert second["pairs_processed"] == 1
    assert second["alerts_recorded"] == 1
    assert second["alerts"][0]["labels_available"] is True

    with db.transaction(org_id=org["id"]) as session:
        row = session.fetchone(
            "SELECT check_count, labels_available, drift_status, report_json "
            "FROM model_drift_monitor_runs WHERE organization_id = ? AND model_run_id = ?",
            (org["id"], "a" * 32),
        )
        alerts = session.fetchall(
            "SELECT action FROM audit_events WHERE organization_id = ? "
            "AND action LIKE 'model.drift.alert.%' ORDER BY id",
            (org["id"],),
        )
    assert row["check_count"] == 2
    assert bool(row["labels_available"]) is True
    assert row["drift_status"] == "moderate_drift_signal"
    assert json.loads(row["report_json"])["performance"]["labels_available"] is True
    assert [item["action"] for item in alerts] == [
        "model.drift.alert.high",
        "model.drift.alert.moderate",
    ]
    with db.transaction(org_id=org["id"]) as session:
        queued = session.fetchall(
            "SELECT state, attempt_count, drift_status FROM model_drift_alert_outbox "
            "WHERE organization_id = ? ORDER BY drift_status",
            (org["id"],),
        )
    assert len(queued) == 2
    assert all(item["state"] == "pending" and item["attempt_count"] == 0 for item in queued)


def test_scheduled_drift_monitor_refuses_unbounded_pair_counts(tmp_path):
    app, org, _user = _seed_org_and_production_model(tmp_path)
    with pytest.raises(ValueError, match="max_pairs"):
        scheduled.run_scheduled_drift_monitor(
            app.extensions["db"], _StorageStub(),
            organization_id=org["id"], max_pairs=501,
        )



def test_drift_alert_outbox_retries_delivery_and_uses_idempotent_event_ids(tmp_path, monkeypatch):
    application, org, _user = _seed_org_and_production_model(tmp_path)
    db = application.extensions["db"]
    storage = _StorageStub()

    monkeypatch.setattr(
        scheduled,
        "analyze_model_drift",
        lambda _bundle, _frame: {
            "drift": {"status": "high_drift_signal", "summary": {"features_compared": 2}},
            "performance": {"labels_available": False},
        },
    )
    result = scheduled.run_scheduled_drift_monitor(
        db, storage, organization_id=org["id"], max_pairs=10
    )
    assert result["alerts_recorded"] == 1

    calls = []
    def fail_once(url, secret, payload):
        calls.append((url, secret, payload))
        raise TimeoutError("test transport timeout")

    first = scheduled.dispatch_pending_drift_alerts(
        db,
        organization_id=org["id"],
        webhook_url="https://alerts.example.test/bankpropensity",
        webhook_secret="s" * 40,
        send=fail_once,
    )
    assert first["attempted"] == 1
    assert first["retry_scheduled"] == 1
    assert first["pending"] == 1
    stable_alert_id = calls[0][2]["alert_id"]
    assert calls[0][2]["organization_id"] == org["id"]
    assert calls[0][2]["event"] == "bankpropensity.model.drift.detected"

    with db.transaction(org_id=org["id"], immediate=True) as session:
        session.execute(
            "UPDATE model_drift_alert_outbox SET next_attempt_at = ? "
            "WHERE organization_id = ? AND id = ?",
            (utcnow_iso(), org["id"], stable_alert_id),
        )

    delivered_payloads = []
    def succeed(url, secret, payload):
        delivered_payloads.append(payload)

    second = scheduled.dispatch_pending_drift_alerts(
        db,
        organization_id=org["id"],
        webhook_url="https://alerts.example.test/bankpropensity",
        webhook_secret="s" * 40,
        send=succeed,
    )
    assert second["delivered"] == 1
    assert second["pending"] == 0
    assert delivered_payloads[0]["alert_id"] == stable_alert_id
    with db.transaction(org_id=org["id"]) as session:
        saved = session.fetchone(
            "SELECT state, attempt_count, delivered_at, last_error "
            "FROM model_drift_alert_outbox WHERE organization_id = ? AND id = ?",
            (org["id"], stable_alert_id),
        )
    assert saved["state"] == "delivered"
    assert saved["attempt_count"] == 2
    assert saved["delivered_at"]
    assert saved["last_error"] is None


def test_drift_alert_delivery_rejects_non_https_endpoints(tmp_path):
    app, org, _user = _seed_org_and_production_model(tmp_path)
    with pytest.raises(ValueError, match="HTTPS"):
        scheduled.dispatch_pending_drift_alerts(
            app.extensions["db"],
            organization_id=org["id"],
            webhook_url="http://alerts.example.test/bankpropensity",
            webhook_secret="s" * 40,
        )
