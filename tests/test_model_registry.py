"""Model registry lifecycle, isolation, and immutable audit-history tests."""

from __future__ import annotations

import re

import pytest

from bankpropensity.auth import create_organization, provision_user
from bankpropensity.model_registry import (
    ModelRegistryError,
    registry_snapshot,
    transition_model_registry,
)
from bankpropensity.web import create_app


def _app(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "CSRF_ENABLED": False,
            "SECRET_KEY": "registry-test-secret-key-at-least-32-characters",
            "ARTIFACT_SIGNING_KEY": "registry-test-signing-key-at-least-32-characters",
            "DATA_ROOT": tmp_path,
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'registry.db').as_posix()}",
        }
    )
    db = app.extensions["db"]
    org = create_organization(db, name="Registry Org", slug="registry-org")
    user = provision_user(
        db,
        organization_id=org["id"],
        email="registry-owner@example.test",
        password="RegistryOwner!12345",
        display_name="Registry Owner",
        role="owner",
    )
    return app, org, user


def _seed_successful_model(db, org_id, user_id, run_id, dataset_id, *, target="outcome"):
    from bankpropensity.db import utcnow_iso

    now = utcnow_iso()
    with db.transaction(org_id=org_id, user_id=user_id, immediate=True) as session:
        existing_dataset = session.fetchone(
            "SELECT id FROM datasets WHERE organization_id = ? AND id = ?",
            (org_id, dataset_id),
        )
        if not existing_dataset:
            session.execute(
                "INSERT INTO datasets "
                "(id, organization_id, created_by, filename, extension, object_key, metadata, "
                "metadata_schema_version, row_count, column_count, "
                "size_bytes, sha256, status, created_at) "
                "VALUES (?, ?, ?, ?, '.csv', ?, '{}', 2, 100, 3, 4096, ?, 'ready', ?)",
                (
                    dataset_id, org_id, user_id, f"{dataset_id}.csv",
                    f"org/{org_id}/datasets/{dataset_id}.csv", "a" * 64, now,
                ),
            )
        session.execute(
            "INSERT INTO model_runs "
            "(id, organization_id, dataset_id, created_by, champion_name, target_column, "
            "positive_label, object_key, artifact_sha256, metadata, metadata_schema_version, "
            "status, created_at, completed_at) "
            "VALUES (?, ?, ?, ?, 'Logistic Regression', ?, 'yes', ?, ?, ?, 2, 'succeeded', ?, ?)",
            (
                run_id, org_id, dataset_id, user_id, target,
                f"org/{org_id}/models/{run_id}.joblib", "b" * 64,
                '{"task_type":"binary_classification"}', now, now,
            ),
        )


def test_registry_requires_approval_and_supports_promotion_and_rollback(tmp_path):
    application, org, user = _app(tmp_path)
    db = application.extensions["db"]
    run_a = "a" * 32
    run_b = "b" * 32
    dataset_id = "c" * 32
    _seed_successful_model(db, org["id"], user["id"], run_a, dataset_id)
    _seed_successful_model(db, org["id"], user["id"], run_b, dataset_id)
    reviewer = provision_user(
        db,
        organization_id=org["id"],
        email="independent-reviewer@example.test",
        password="IndependentReviewer!123",
        display_name="Independent Reviewer",
        role="owner",
    )
    release_manager = provision_user(
        db,
        organization_id=org["id"],
        email="separate-release-manager@example.test",
        password="SeparateReleaseManager!123",
        display_name="Separate Release Manager",
        role="owner",
    )

    registered_a = transition_model_registry(
        db,
        organization_id=org["id"],
        actor_user_id=user["id"],
        model_run_id=run_a,
        action="register",
        note="Initial candidate registration",
    )
    assert registered_a["entry"]["lifecycle_state"] == "registered"
    assert registered_a["entry"]["version"] == 1

    with pytest.raises(ModelRegistryError, match="Only an approved"):
        transition_model_registry(
            db,
            organization_id=org["id"],
            actor_user_id=user["id"],
            model_run_id=run_a,
            action="promote",
            note="Attempted early promotion",
        )

    with pytest.raises(ModelRegistryError, match="cannot independently approve"):
        transition_model_registry(
            db,
            organization_id=org["id"],
            actor_user_id=user["id"],
            model_run_id=run_a,
            action="approve",
            note="Creator attempted self approval",
        )

    approved_a = transition_model_registry(
        db,
        organization_id=org["id"],
        actor_user_id=reviewer["id"],
        model_run_id=run_a,
        action="approve",
        note="Independent reviewer checked metrics and limitations",
    )
    assert approved_a["entry"]["lifecycle_state"] == "approved"

    with pytest.raises(ModelRegistryError, match="cannot promote or roll back"):
        transition_model_registry(
            db,
            organization_id=org["id"],
            actor_user_id=user["id"],
            model_run_id=run_a,
            action="promote",
            note="Creator attempted self promotion",
        )

    with pytest.raises(ModelRegistryError, match="approver cannot independently promote"):
        transition_model_registry(
            db,
            organization_id=org["id"],
            actor_user_id=reviewer["id"],
            model_run_id=run_a,
            action="promote",
            note="Reviewer attempted self promotion",
        )

    production_a = transition_model_registry(
        db,
        organization_id=org["id"],
        actor_user_id=release_manager["id"],
        model_run_id=run_a,
        action="promote",
        note="Separate release manager promotes after independent review",
    )
    assert production_a["entry"]["lifecycle_state"] == "production"

    transition_model_registry(
        db,
        organization_id=org["id"],
        actor_user_id=user["id"],
        model_run_id=run_b,
        action="register",
        note="Register challenger candidate",
    )
    transition_model_registry(
        db,
        organization_id=org["id"],
        actor_user_id=reviewer["id"],
        model_run_id=run_b,
        action="approve",
        note="Reviewed challenger validation evidence",
    )
    with pytest.raises(ModelRegistryError, match="approver cannot independently promote"):
        transition_model_registry(
            db,
            organization_id=org["id"],
            actor_user_id=reviewer["id"],
            model_run_id=run_b,
            action="promote",
            note="Reviewer attempted to promote the challenger they approved",
        )

    promoted_b = transition_model_registry(
        db,
        organization_id=org["id"],
        actor_user_id=release_manager["id"],
        model_run_id=run_b,
        action="promote",
        note="Separate release manager promotes reviewed challenger",
    )
    assert promoted_b["entry"]["lifecycle_state"] == "production"
    assert next(
        version
        for version in promoted_b["versions"]
        if version["model_run_id"] == run_a
    )["lifecycle_state"] == "approved"

    with pytest.raises(ModelRegistryError, match="approver cannot independently promote"):
        transition_model_registry(
            db,
            organization_id=org["id"],
            actor_user_id=reviewer["id"],
            model_run_id=run_b,
            action="rollback",
            target_model_run_id=run_a,
            note="Reviewer attempted to roll back a version they approved",
        )

    rolled_back = transition_model_registry(
        db,
        organization_id=org["id"],
        actor_user_id=release_manager["id"],
        model_run_id=run_b,
        action="rollback",
        target_model_run_id=run_a,
        note="Rollback after verified operational regression",
    )
    assert rolled_back["entry"]["model_run_id"] == run_b
    assert rolled_back["entry"]["lifecycle_state"] == "approved"
    assert next(
        version for version in rolled_back["versions"]
        if version["model_run_id"] == run_a
    )["lifecycle_state"] == "production"
    assert any(event["action"] == "rollback" for event in rolled_back["events"])
    assert len(rolled_back["events"]) >= 7


def test_registry_is_tenant_scoped_and_events_are_append_only(tmp_path):
    app, org_a, user_a = _app(tmp_path)
    db = app.extensions["db"]
    org_b = create_organization(db, name="Other Registry Org", slug="other-registry-org")
    _user_b = provision_user(
        db,
        organization_id=org_b["id"],
        email="other-owner@example.test",
        password="OtherRegistryOwner!123",
        display_name="Other Owner",
        role="owner",
    )
    run_id = "d" * 32
    _seed_successful_model(db, org_a["id"], user_a["id"], run_id, "e" * 32)

    state_a = transition_model_registry(
        db,
        organization_id=org_a["id"],
        actor_user_id=user_a["id"],
        model_run_id=run_id,
        action="register",
        note="Tenant A registration note",
    )
    assert state_a["entry"] is not None
    assert registry_snapshot(
        db, organization_id=org_b["id"], model_run_id=run_id
    ) == {"entry": None, "versions": [], "events": []}

    event_id = state_a["events"][0]["id"]
    with pytest.raises(Exception, match="append-only"):
        with db.transaction(org_id=org_a["id"], user_id=user_a["id"], immediate=True) as session:
            session.execute(
                "UPDATE model_registry_events SET note = ? WHERE organization_id = ? AND id = ?",
                ("tampered audit note", org_a["id"], event_id),
            )


def test_registry_endpoint_is_readable_but_lifecycle_is_admin_only(tmp_path):
    application, org, owner = _app(tmp_path)
    db = application.extensions["db"]
    run_id = "f" * 32
    _seed_successful_model(db, org["id"], owner["id"], run_id, "9" * 32)

    owner_client = application.test_client()
    response = owner_client.get(f"/models/{run_id}/registry")
    # Authentication is required; the route is still tenant-scoped.
    assert response.status_code == 302

    provision_user(
        db,
        organization_id=org["id"],
        email="registry-analyst@example.test",
        password="RegistryAnalyst!12345",
        display_name="Registry Analyst",
        role="analyst",
    )
    analyst_client = application.test_client()
    login_page = analyst_client.get("/login")
    csrf_match = re.search(
        r'name="csrf_token" value="([^"]+)"',
        login_page.get_data(as_text=True),
    )
    login_response = analyst_client.post(
        "/login",
        data={
            "email": "registry-analyst@example.test",
            "password": "RegistryAnalyst!12345",
            "csrf_token": csrf_match.group(1) if csrf_match else "",
        },
        follow_redirects=False,
    )
    assert login_response.status_code == 302
    readable = analyst_client.get(f"/models/{run_id}/registry")
    assert readable.status_code == 200
    assert readable.get_json() == {"entry": None, "versions": [], "events": []}

    forbidden = analyst_client.post(
        f"/models/{run_id}/registry",
        data={"action": "register", "note": "Analyst must not approve models"},
    )
    assert forbidden.status_code == 403

