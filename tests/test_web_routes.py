"""Authenticated route and async background-job workflow tests."""

import json
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from io import BytesIO

import pytest

pytest.importorskip("flask")

import bankpropensity.jobs as jobs_module
from bankpropensity.auth import create_organization, provision_user
from bankpropensity.jobs import (
    cleanup_expired_guest_workspaces,
    reconcile_deleting_resources,
)
from bankpropensity.storage import Storage
from bankpropensity.web import create_app
from bankpropensity.worker import run_worker_loop


def sample_csv(rows=240):
    import numpy as np
    import pandas as pd

    rng = np.random.default_rng(13)
    age = rng.integers(22, 68, rows)
    balance = rng.normal(1400, 900, rows)
    job = rng.choice(["admin", "technician", "retired"], rows)
    housing_loan = np.where(rng.random(rows) < 0.5, "yes", "no")
    p = 1 / (1 + np.exp(-(-1.4 + 0.02 * (age - 40) + 0.0004 * balance + 0.5 * (job == "retired"))))
    target = np.where(rng.random(rows) < p, "yes", "no")
    return (
        pd.DataFrame(
            {
                "age": age,
                "balance": balance,
                "job": job,
                "housing_loan": housing_loan,
                "subscribed": target,
            }
        )
        .to_csv(index=False)
        .encode()
    )


def _make_app_and_user(tmp_path, *, csrf_enabled=False, role="owner"):
    app = create_app(
        {
            "TESTING": True,
            "CSRF_ENABLED": csrf_enabled,
            "SECRET_KEY": "test-secret-key-with-at-least-32-bytes",
            "ARTIFACT_SIGNING_KEY": "test-signing-key-with-at-least-32-bytes",
            "DATA_ROOT": tmp_path,
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'app.db').as_posix()}",
        }
    )
    db = app.extensions["db"]
    org = create_organization(db, name="Acme Bank", slug="acme-bank")
    user = provision_user(
        db,
        organization_id=org["id"],
        email="owner@acme.test",
        password="StrongPassword!123",
        display_name="Alice Owner",
        role=role,
    )
    return app, org, user


def _login(client, email="owner@acme.test", password="StrongPassword!123"):
    resp = client.get("/login")
    match = re.search(r'name="csrf_token" value="([^"]+)"', resp.get_data(as_text=True))
    token = match.group(1) if match else ""
    data = {"email": email, "password": password}
    if token:
        data["csrf_token"] = token
    res = client.post("/login", data=data, follow_redirects=False)
    assert res.status_code == 302
    return client


def _csrf_token(client, path="/"):
    page = client.get(path)
    match = re.search(r'name="csrf_token" value="([^"]+)"', page.get_data(as_text=True))
    return match.group(1) if match else ""


def test_upload_train_predict_batch_and_exports(tmp_path):
    app, _org, _user = _make_app_and_user(tmp_path, csrf_enabled=False)
    client = _login(app.test_client())
    store = Storage(tmp_path, signing_key=app.config["ARTIFACT_SIGNING_KEY"])

    response = client.post(
        "/datasets/upload",
        data={"file": (BytesIO(sample_csv()), "campaign.csv")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 302
    dataset_url = response.headers["Location"]
    page = client.get(dataset_url)
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'data-recommended-target="subscribed"' in html
    assert 'value="subscribed"' in html
    assert "Suggested prediction target: subscribed" in html
    assert "AUTOMATED ML ASSESSMENT" in html
    assert "Binary classification" in html
    # Count only the column-profile table; AutoML adds separate candidate tables.
    column_table = re.search(
        r"<caption>Summary statistics per column.*?</table>", html, flags=re.DOTALL
    )
    assert column_table
    assert column_table.group(0).count("<td><b>") == 5

    match = re.search(r"/datasets/([a-f0-9]{32})$", dataset_url)
    assert match
    dataset_id = match.group(1)

    trained = client.post(
        f"/datasets/{dataset_id}/train",
        data={
            "target_column": "subscribed",
            "positive_label": "yes",
            "test_size": "0.2",
            "scratch_epochs": "200",
            "rf_estimators": "25",
        },
    )
    assert trained.status_code == 302
    job_url = trained.headers["Location"]
    assert "/jobs/" in job_url
    job_id = job_url.rstrip("/").split("/")[-1]

    # Run the real background worker to process the queued training job.
    assert run_worker_loop(app.extensions["db"], store, once=True) == 1
    job_json = client.get(f"/api/v1/jobs/{job_id}").get_json()
    assert job_json["status"] == "succeeded"
    assert job_json["attempt_count"] == 1
    assert job_json["max_attempts"] == 3
    run_id = job_json["result"]["model_run_id"]

    model_page = client.get(f"/models/{run_id}")
    assert model_page.status_code == 200

    # Schema-driven form prediction.
    form_score = client.post(
        f"/models/{run_id}/predict",
        data={
            "input_mode": "form",
            "field__age": "38",
            "field__balance": "1200",
            "field__job": "admin",
        },
    )
    assert form_score.status_code == 200
    assert b"Largest score influences" in form_score.data

    # Raw JSON prediction.
    score = client.post(
        f"/models/{run_id}/predict",
        data={"input_mode": "json", "record_json": '{"balance": 1200, "job": "admin"}'},
    )
    assert score.status_code == 200, score.get_data(as_text=True)
    assert b"Largest score influences" in score.data
    assert b"ESTIMATED POSITIVE-CLASS PROBABILITY" in score.data

    # Invalid JSON returns HTTP 400 and preserves exact user text.
    invalid_record = "{not valid json"
    failed_score = client.post(
        f"/models/{run_id}/predict",
        data={"input_mode": "json", "record_json": invalid_record},
    )
    assert failed_score.status_code == 400
    assert invalid_record.encode() in failed_score.data

    # Async batch scoring job.
    batch = client.post(
        f"/models/{run_id}/batch-score",
        data={"file": (BytesIO(sample_csv(12)), "batch.csv")},
        content_type="multipart/form-data",
    )
    assert batch.status_code == 302
    batch_job_id = batch.headers["Location"].rstrip("/").split("/")[-1]
    assert run_worker_loop(app.extensions["db"], store, once=True) == 1
    batch_json = client.get(f"/api/v1/jobs/{batch_job_id}").get_json()
    assert batch_json["status"] == "succeeded"
    drift = batch_json["result"]["drift_report"]
    assert drift["available"] is True
    assert drift["rows_compared"] == 12
    assert drift["feature_count"] > 0
    export_id = batch_json["result"]["export_id"]
    download = client.get(f"/exports/{export_id}")
    assert download.status_code == 200
    assert download.mimetype == "text/csv"
    assert b"propensity_probability" in download.data

    assert client.get(f"/models/{run_id}/report.pdf").data.startswith(b"%PDF-")
    assert client.get(f"/models/{run_id}/metrics.xlsx").data[:2] == b"PK"


def test_csrf_rejects_missing_token_when_enabled(tmp_path):
    app, _org, _user = _make_app_and_user(tmp_path, csrf_enabled=True)
    client = app.test_client()
    response = client.post("/login", data={"email": "owner@acme.test", "password": "x"})
    assert response.status_code == 400
    assert b"Error 400" in response.data or b"We could not complete" in response.data

    # Valid CSRF login + upload works cleanly.
    _login(client)
    token = _csrf_token(client, "/datasets/upload")
    assert token
    bad_upload = client.post(
        "/datasets/upload",
        data={"file": (BytesIO(sample_csv()), "c.csv")},
        content_type="multipart/form-data",
    )
    assert bad_upload.status_code == 400
    ok_upload = client.post(
        "/datasets/upload",
        data={"csrf_token": token, "file": (BytesIO(sample_csv()), "c.csv")},
        content_type="multipart/form-data",
    )
    assert ok_upload.status_code == 302


def test_alternative_target_requires_explicit_confirmation_and_excludes_other_outcome(tmp_path):
    app, _org, _user = _make_app_and_user(tmp_path, csrf_enabled=False)
    client = _login(app.test_client())
    store = Storage(tmp_path, signing_key=app.config["ARTIFACT_SIGNING_KEY"])
    uploaded = client.post(
        "/datasets/upload",
        data={"file": (BytesIO(sample_csv()), "campaign.csv")},
        content_type="multipart/form-data",
    )
    dataset_id = uploaded.headers["Location"].rstrip("/").split("/")[-1]

    rejected = client.post(
        f"/datasets/{dataset_id}/train",
        data={
            "target_column": "housing_loan",
            "positive_label": "yes",
            "test_size": "0.2",
            "scratch_epochs": "200",
            "rf_estimators": "25",
        },
    )
    assert rejected.status_code == 400
    page_text = rejected.get_data(as_text=True)
    assert "recommends" in page_text
    assert "subscribed" in page_text
    # Form state must be preserved on validation failure!
    assert 'value="housing_loan"' in page_text

    accepted = client.post(
        f"/datasets/{dataset_id}/train",
        data={
            "target_column": "housing_loan",
            "positive_label": "yes",
            "confirm_alternative_target": "yes",
            "test_size": "0.2",
            "scratch_epochs": "200",
            "rf_estimators": "25",
        },
    )
    assert accepted.status_code == 302
    job_id = accepted.headers["Location"].rstrip("/").split("/")[-1]
    assert run_worker_loop(app.extensions["db"], store, once=True) == 1
    run_id = client.get(f"/api/v1/jobs/{job_id}").get_json()["result"]["model_run_id"]
    model_page = client.get(f"/models/{run_id}")
    assert model_page.status_code == 200
    assert b"subscribed were excluded" in model_page.data


def test_privacy_and_terms_pages_are_public_without_creating_guest_workspaces(tmp_path):
    app = create_app(
        {
            'TESTING': True,
            'ENVIRONMENT': 'demo',
            'GUEST_ACCESS_ENABLED': True,
            'SECRET_KEY': 'guest-test-secret-key-with-at-least-32-bytes',
            'ARTIFACT_SIGNING_KEY': 'guest-test-signing-key-with-at-least-32-bytes',
            'DATA_ROOT': tmp_path,
            'DATABASE_URL': f"sqlite:///{(tmp_path / 'public-docs.db').as_posix()}",
            'AUTO_MIGRATE': True,
        }
    )
    client = app.test_client()
    privacy = client.get('/privacy')
    terms = client.get('/terms')
    assert privacy.status_code == 200
    assert terms.status_code == 200
    assert b'deterministic SHA-256 hash' in privacy.data
    assert b'no browser activity for 24 hours' in privacy.data
    assert b'causal-uplift model' in terms.data
    with app.extensions['db'].transaction() as session:
        organization_count = session.scalar('SELECT COUNT(*) FROM organizations')
    assert organization_count == 0


def test_public_landing_is_separate_from_authenticated_workspace(tmp_path):
    app, _org, _user = _make_app_and_user(tmp_path, csrf_enabled=False)
    client = app.test_client()

    landing = client.get("/")
    assert landing.status_code == 200
    landing_html = landing.get_data(as_text=True)
    assert "Understand Your Customers." in landing_html
    assert "Predict Their Next Move." in landing_html
    assert 'href="/login"' in landing_html
    assert "Your recent datasets" not in landing_html

    # The marketing page is public and does not require a provisioned user session.
    with client.session_transaction() as browser_session:
        assert "user_id" not in browser_session

    # The existing main.index endpoint now resolves to the authenticated workspace.
    workspace_redirect = client.get("/workspace", follow_redirects=False)
    assert workspace_redirect.status_code == 302
    assert "/login" in workspace_redirect.headers["Location"]

    _login(client)
    workspace = client.get("/workspace")
    assert workspace.status_code == 200
    assert b"Workspace overview" in workspace.data
    assert b"DATASETS" in workspace.data
    assert b"TRAINED MODELS" in workspace.data
    assert b"Recent datasets" in workspace.data
    assert b"Recent model runs" in workspace.data


def test_public_guest_mode_has_no_login_gate_and_isolates_browser_workspaces(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "ENVIRONMENT": "demo",
            "GUEST_ACCESS_ENABLED": True,
            "CSRF_ENABLED": True,
            "SECRET_KEY": "guest-test-secret-key-with-at-least-32-bytes",
            "ARTIFACT_SIGNING_KEY": "guest-test-signing-key-with-at-least-32-bytes",
            "DATA_ROOT": tmp_path,
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'guest.db').as_posix()}",
            "AUTO_MIGRATE": True,
        }
    )
    first_browser = app.test_client()
    second_browser = app.test_client()

    first_home = first_browser.get("/")
    second_home = second_browser.get("/")
    assert first_home.status_code == 200
    assert second_home.status_code == 200
    assert b"No sign-up" in first_home.data
    assert b"Private guest session" in first_home.data

    with first_browser.session_transaction() as first_session:
        first_org = first_session["org_id"]
        first_user = first_session["user_id"]
        assert first_session["guest_workspace"] is True
    with second_browser.session_transaction() as second_session:
        second_org = second_session["org_id"]
        second_user = second_session["user_id"]
        assert second_session["guest_workspace"] is True

    assert first_org != second_org
    assert first_user != second_user
    assert first_browser.get("/login").status_code == 302

    upload_page = first_browser.get("/datasets/upload")
    assert upload_page.status_code == 200
    csrf_match = re.search(
        r'name="csrf_token" value="([^"]+)"',
        upload_page.get_data(as_text=True),
    )
    assert csrf_match
    uploaded = first_browser.post(
        "/datasets/upload",
        data={
            "csrf_token": csrf_match.group(1),
            "file": (BytesIO(sample_csv()), "guest-private.csv"),
        },
        content_type="multipart/form-data",
        follow_redirects=False,
    )
    assert uploaded.status_code == 302
    dataset_url = uploaded.headers["Location"]
    assert first_browser.get(dataset_url).status_code == 200

    dataset_id = dataset_url.rstrip("/").split("/")[-1]
    assert second_browser.get(f"/datasets/{dataset_id}").status_code == 404

def _upload_and_train_for_deletion(app, client, store, filename):
    uploaded = client.post(
        "/datasets/upload",
        data={"file": (BytesIO(sample_csv()), filename)},
        content_type="multipart/form-data",
    )
    assert uploaded.status_code == 302
    dataset_id = uploaded.headers["Location"].rstrip("/").split("/")[-1]
    queued = client.post(
        f"/datasets/{dataset_id}/train",
        data={
            "target_column": "subscribed",
            "positive_label": "yes",
            "test_size": "0.2",
            "scratch_epochs": "200",
            "rf_estimators": "25",
        },
    )
    assert queued.status_code == 302
    job_id = queued.headers["Location"].rstrip("/").split("/")[-1]
    assert run_worker_loop(app.extensions["db"], store, once=True) == 1
    result = client.get(f"/api/v1/jobs/{job_id}").get_json()
    assert result["status"] == "succeeded"
    return dataset_id, result["result"]["model_run_id"]


def test_dataset_and_model_deletion_state_transitions_are_valid(tmp_path):
    app, _org, _user = _make_app_and_user(tmp_path, csrf_enabled=False)
    client = _login(app.test_client())
    store = Storage(tmp_path, signing_key=app.config["ARTIFACT_SIGNING_KEY"])

    _dataset_id, model_id = _upload_and_train_for_deletion(
        app, client, store, "delete-model.csv"
    )
    assert client.post(
        f"/models/{model_id}/promotion", data={"action": "promote"}
    ).status_code == 302
    model_deleted = client.post(f"/models/{model_id}/delete")
    assert model_deleted.status_code == 302
    with app.extensions["db"].transaction() as session:
        model = session.fetchone(
            "SELECT status, is_promoted FROM model_runs WHERE id = ?", (model_id,)
        )
    assert model["status"] == "deleted"
    assert not bool(model["is_promoted"])

    dataset_id_2, model_id_2 = _upload_and_train_for_deletion(
        app, client, store, "delete-dataset.csv"
    )
    assert client.post(
        f"/models/{model_id_2}/promotion", data={"action": "promote"}
    ).status_code == 302
    dataset_deleted = client.post(f"/datasets/{dataset_id_2}/delete")
    assert dataset_deleted.status_code == 302
    with app.extensions["db"].transaction() as session:
        dataset = session.fetchone("SELECT status FROM datasets WHERE id = ?", (dataset_id_2,))
        model = session.fetchone(
            "SELECT status, is_promoted FROM model_runs WHERE id = ?", (model_id_2,)
        )
    assert dataset["status"] == "deleted"
    assert model["status"] == "deleted"
    assert not bool(model["is_promoted"])
    assert not store.dataset_dir(dataset_id_2).exists()
    assert not store.model_dir(model_id_2).exists()


def test_guest_creation_budget_survives_cookie_reset(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "ENVIRONMENT": "demo",
            "GUEST_ACCESS_ENABLED": True,
            "CSRF_ENABLED": True,
            "SECRET_KEY": "guest-test-secret-key-with-at-least-32-bytes",
            "ARTIFACT_SIGNING_KEY": "guest-test-signing-key-with-at-least-32-bytes",
            "DATA_ROOT": tmp_path,
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'guest-budget.db').as_posix()}",
            "AUTO_MIGRATE": True,
        }
    )
    responses = [app.test_client().get("/") for _ in range(10)]
    assert all(response.status_code == 200 for response in responses)
    with app.extensions["db"].transaction() as session:
        audit = session.fetchone(
            "SELECT source_ip, source_ip_hash FROM audit_events "
            "WHERE action = 'workspace.guest_created' ORDER BY id LIMIT 1"
        )
    assert audit is not None
    assert audit["source_ip"] is None
    assert len(audit["source_ip_hash"]) == 64
    eleventh = app.test_client().get("/")
    assert eleventh.status_code == 429


def test_guest_request_refreshes_last_activity_timestamp(tmp_path):
    app = create_app(
        {
            'TESTING': True,
            'ENVIRONMENT': 'demo',
            'GUEST_ACCESS_ENABLED': True,
            'CSRF_ENABLED': True,
            'SECRET_KEY': 'guest-test-secret-key-with-at-least-32-bytes',
            'ARTIFACT_SIGNING_KEY': 'guest-test-signing-key-with-at-least-32-bytes',
            'DATA_ROOT': tmp_path,
            'DATABASE_URL': f"sqlite:///{(tmp_path / 'guest-activity.db').as_posix()}",
            'AUTO_MIGRATE': True,
        }
    )
    client = app.test_client()
    assert client.get('/').status_code == 200
    with client.session_transaction() as browser_session:
        organization_id = browser_session['org_id']
        browser_session['_guest_activity_touch_at'] = int(time.time()) - 600
    old_activity = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    with app.extensions['db'].transaction(immediate=True) as session:
        session.execute(
            'UPDATE organizations SET last_activity_at = ? WHERE id = ?',
            (old_activity, organization_id),
        )

    response = client.get('/datasets/upload')
    assert response.status_code == 200
    with app.extensions['db'].transaction() as session:
        row = session.fetchone(
            'SELECT last_activity_at FROM organizations WHERE id = ?',
            (organization_id,),
        )
    assert row is not None
    assert row['last_activity_at'] > old_activity


def test_expired_guest_workspace_removes_uploaded_dataset_and_artifacts(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "ENVIRONMENT": "demo",
            "GUEST_ACCESS_ENABLED": True,
            "CSRF_ENABLED": True,
            "SECRET_KEY": "guest-test-secret-key-with-at-least-32-bytes",
            "ARTIFACT_SIGNING_KEY": "guest-test-signing-key-with-at-least-32-bytes",
            "DATA_ROOT": tmp_path,
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'guest-cleanup.db').as_posix()}",
            "AUTO_MIGRATE": True,
        }
    )
    client = app.test_client()
    client.get("/")
    with client.session_transaction() as browser_session:
        organization_id = browser_session["org_id"]

    upload_page = client.get("/datasets/upload")
    token_match = re.search(
        r'name="csrf_token" value="([^"]+)"', upload_page.get_data(as_text=True)
    )
    assert token_match
    uploaded = client.post(
        "/datasets/upload",
        data={
            "csrf_token": token_match.group(1),
            "file": (BytesIO(sample_csv()), "expired-guest.csv"),
        },
        content_type="multipart/form-data",
    )
    assert uploaded.status_code == 302
    dataset_id = uploaded.headers["Location"].rstrip("/").split("/")[-1]
    store = Storage(tmp_path, signing_key=app.config["ARTIFACT_SIGNING_KEY"])
    assert store.dataset_dir(dataset_id).exists()

    current_time = datetime.now(timezone.utc)
    expired_at = (current_time - timedelta(days=2)).isoformat()
    with app.extensions["db"].transaction(immediate=True) as session:
        session.execute(
            "UPDATE organizations SET created_at = ?, last_activity_at = ? WHERE id = ?",
            (expired_at, current_time.isoformat(), organization_id),
        )

    # A workspace may be older than the retention window but must survive while
    # the visitor is still active.
    removed = cleanup_expired_guest_workspaces(
        app.extensions["db"], store, now=current_time
    )
    assert removed == 0
    assert store.dataset_dir(dataset_id).exists()

    # Once last activity is also beyond the retention window, cleanup should run.
    with app.extensions["db"].transaction(immediate=True) as session:
        session.execute(
            "UPDATE organizations SET last_activity_at = ? WHERE id = ?",
            (expired_at, organization_id),
        )
    removed = cleanup_expired_guest_workspaces(
        app.extensions["db"], store, now=current_time
    )
    assert removed == 1
    assert not store.dataset_dir(dataset_id).exists()
    with app.extensions["db"].transaction() as session:
        dataset = session.fetchone("SELECT status FROM datasets WHERE id = ?", (dataset_id,))
        organization = session.fetchone(
            "SELECT disabled_at FROM organizations WHERE id = ?", (organization_id,)
        )
    assert dataset["status"] == "deleted"
    assert organization["disabled_at"] is not None

def test_dataset_training_picker_supports_multiclass_and_regression_targets(tmp_path):
    import pandas as pd

    app, _org, _user = _make_app_and_user(tmp_path, csrf_enabled=False)
    client = _login(app.test_client())

    multiclass_frame = pd.DataFrame(
        {
            "customer_age": [22 + index % 45 for index in range(180)],
            "account_balance": [float((index * 37) % 9000) for index in range(180)],
            "risk_grade": ["low", "medium", "high"] * 60,
        }
    )
    uploaded = client.post(
        "/datasets/upload",
        data={
            "file": (
                BytesIO(multiclass_frame.to_csv(index=False).encode()),
                "risk-grades.csv",
            )
        },
        content_type="multipart/form-data",
    )
    assert uploaded.status_code == 302
    multi_page = client.get(uploaded.headers["Location"])
    assert multi_page.status_code == 200
    multi_html = multi_page.get_data(as_text=True)
    assert 'value="risk_grade"' in multi_html
    assert 'data-task-type="multiclass_classification"' in multi_html
    assert 'data-recommended-target="risk_grade"' in multi_html
    assert 'id="positive-label-field" hidden' in multi_html

    regression_frame = pd.DataFrame(
        {
            "tenure_months": [index % 50 for index in range(240)],
            "revenue": [float(120 + index * 4.25 + (index % 7) * 1.3) for index in range(240)],
        }
    )
    uploaded_regression = client.post(
        "/datasets/upload",
        data={
            "file": (
                BytesIO(regression_frame.to_csv(index=False).encode()),
                "revenue-target.csv",
            )
        },
        content_type="multipart/form-data",
    )
    assert uploaded_regression.status_code == 302
    regression_page = client.get(uploaded_regression.headers["Location"])
    assert regression_page.status_code == 200
    regression_html = regression_page.get_data(as_text=True)
    assert 'value="revenue"' in regression_html
    assert 'data-task-type="regression"' in regression_html
    assert 'data-recommended-target="revenue"' in regression_html
    assert 'id="positive-label-field" hidden' in regression_html



def test_ambiguous_binary_targets_require_manual_business_selection(tmp_path):
    import numpy as np
    import pandas as pd

    app, _org, _user = _make_app_and_user(tmp_path, csrf_enabled=False)
    client = _login(app.test_client())
    rng = np.random.default_rng(712)
    rows = 900
    frame = pd.DataFrame(
        {
            "default": np.where(rng.random(rows) < 0.08, "yes", "no"),
            "y": np.where(rng.random(rows) < 0.13, "yes", "no"),
            "balance": rng.normal(1200, 450, rows),
        }
    )
    uploaded = client.post(
        "/datasets/upload",
        data={"file": (BytesIO(frame.to_csv(index=False).encode()), "bank-targets.csv")},
        content_type="multipart/form-data",
    )
    assert uploaded.status_code == 302
    dataset_id = uploaded.headers["Location"].rstrip("/").split("/")[-1]
    profile_page = client.get(uploaded.headers["Location"])
    html = profile_page.get_data(as_text=True)
    assert "Multiple plausible prediction targets" in html
    assert 'data-recommended-target=""' in html
    assert 'value="default"' in html
    assert 'value="y"' in html

    queued = client.post(
        f"/datasets/{dataset_id}/train",
        data={
            "target_column": "y",
            "positive_label": "yes",
            "test_size": "0.2",
            "scratch_epochs": "200",
            "rf_estimators": "25",
            "feature_selection_enabled": "1",
            "include_columns": ["default", "balance"],
        },
    )
    assert queued.status_code == 302
    job_id = queued.headers["Location"].rstrip("/").split("/")[-1]
    job = client.get(f"/api/v1/jobs/{job_id}").get_json()
    assert job["status"] == "queued"
    with app.extensions["db"].transaction() as session:
        row = session.fetchone("SELECT payload FROM jobs WHERE id = ?", (job_id,))
    payload = json.loads(row["payload"])
    assert payload["target_column"] == "y"


def test_sensitive_feature_override_requires_justification_and_is_recorded(tmp_path):
    app, _org, _user = _make_app_and_user(tmp_path, csrf_enabled=False)
    client = _login(app.test_client())
    uploaded = client.post(
        "/datasets/upload",
        data={"file": (BytesIO(sample_csv()), "sensitive-features.csv")},
        content_type="multipart/form-data",
    )
    dataset_id = uploaded.headers["Location"].rstrip("/").split("/")[-1]
    profile_page = client.get(uploaded.headers["Location"])
    html = profile_page.get_data(as_text=True)
    age_checkbox = re.search(
        r'<input type="checkbox" name="include_columns" value="age"([^>]*)>',
        html,
    )
    assert age_checkbox
    assert "checked" not in age_checkbox.group(1)

    base_form = {
        "target_column": "subscribed",
        "positive_label": "yes",
        "test_size": "0.2",
        "scratch_epochs": "200",
        "rf_estimators": "25",
        "feature_selection_enabled": "1",
        "include_columns": ["age", "balance", "job", "housing_loan"],
        "allow_sensitive_features": "yes",
    }
    rejected = client.post(f"/datasets/{dataset_id}/train", data=base_form)
    assert rejected.status_code == 400
    assert b"documented justification" in rejected.data

    accepted = client.post(
        f"/datasets/{dataset_id}/train",
        data={
            **base_form,
            "sensitive_feature_justification": (
                "Approved research purpose with necessity, access limitation and safeguards."
            ),
        },
    )
    assert accepted.status_code == 302
    job_id = accepted.headers["Location"].rstrip("/").split("/")[-1]
    store = Storage(tmp_path, signing_key=app.config["ARTIFACT_SIGNING_KEY"])
    assert run_worker_loop(app.extensions["db"], store, once=True) == 1
    job = client.get(f"/api/v1/jobs/{job_id}").get_json()
    assert job["status"] == "succeeded"
    run_id = job["result"]["model_run_id"]
    with app.extensions["db"].transaction() as session:
        model = session.fetchone("SELECT metadata FROM model_runs WHERE id = ?", (run_id,))
    metadata = json.loads(model["metadata"])
    governance = metadata["feature_governance"]
    assert "age" in governance["included_sensitive_columns"]
    assert "age" not in governance["excluded_sensitive_columns"]
    assert "Approved research purpose" in governance["sensitive_feature_justification"]
    assert metadata["data_lineage"]["dataset_sha256"]
    assert metadata["reproducibility"]["scikit_learn_version"]
    assert metadata["model_version"] == run_id


def test_transient_training_failure_is_requeued_then_succeeds(tmp_path, monkeypatch):
    app, _org, _user = _make_app_and_user(tmp_path, csrf_enabled=False)
    client = _login(app.test_client())
    store = Storage(tmp_path, signing_key=app.config["ARTIFACT_SIGNING_KEY"])
    uploaded = client.post(
        "/datasets/upload",
        data={"file": (BytesIO(sample_csv()), "retry.csv")},
        content_type="multipart/form-data",
    )
    dataset_id = uploaded.headers["Location"].rstrip("/").split("/")[-1]
    queued = client.post(
        f"/datasets/{dataset_id}/train",
        data={
            "target_column": "subscribed",
            "positive_label": "yes",
            "test_size": "0.2",
            "scratch_epochs": "200",
            "rf_estimators": "25",
        },
    )
    job_id = queued.headers["Location"].rstrip("/").split("/")[-1]
    original_train_models = jobs_module.train_models
    calls = {"count": 0}

    def fail_once(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise TimeoutError("temporary model-service timeout")
        return original_train_models(*args, **kwargs)

    monkeypatch.setattr(jobs_module, "train_models", fail_once)
    assert run_worker_loop(app.extensions["db"], store, once=True) == 1
    pending = client.get(f"/api/v1/jobs/{job_id}").get_json()
    assert pending["status"] == "queued"
    assert pending["attempt_count"] == 1
    assert pending["error_code"] == "transient_error"

    assert run_worker_loop(app.extensions["db"], store, once=True) == 1
    completed = client.get(f"/api/v1/jobs/{job_id}").get_json()
    assert completed["status"] == "succeeded"
    assert completed["attempt_count"] == 2
    assert calls["count"] == 2


def test_ambiguous_selected_target_runs_leakage_scan_before_job_queue(tmp_path):
    import numpy as np
    import pandas as pd

    app, _org, _user = _make_app_and_user(tmp_path, csrf_enabled=False)
    client = _login(app.test_client())
    rng = np.random.default_rng(412)
    rows = 1200
    default = np.where(rng.random(rows) < 0.08, "yes", "no")
    frame = pd.DataFrame(
        {
            "default": default,
            "default_copy": default.copy(),
            "y": np.where(rng.random(rows) < 0.13, "yes", "no"),
            "balance": rng.normal(1200, 450, rows),
        }
    )
    uploaded = client.post(
        "/datasets/upload",
        data={
            "file": (
                BytesIO(frame.to_csv(index=False).encode("utf-8")),
                "ambiguous-targets.csv",
            )
        },
        content_type="multipart/form-data",
    )
    assert uploaded.status_code == 302
    dataset_id = uploaded.headers["Location"].rstrip("/").split("/")[-1]

    with app.extensions["db"].transaction() as session:
        dataset = session.fetchone("SELECT metadata FROM datasets WHERE id = ?", (dataset_id,))
    profile = json.loads(dataset["metadata"])["profile"]["automl"]
    assert profile["problem_type"] == "undetermined"

    queued = client.post(
        f"/datasets/{dataset_id}/train",
        data={
            "target_column": "default",
            "positive_label": "yes",
            "test_size": "0.2",
            "scratch_epochs": "200",
            "rf_estimators": "25",
        },
    )
    assert queued.status_code == 302, queued.get_data(as_text=True)
    job_id = queued.headers["Location"].rstrip("/").split("/")[-1]
    with app.extensions["db"].transaction() as session:
        job = session.fetchone("SELECT payload FROM jobs WHERE id = ?", (job_id,))
    payload = json.loads(job["payload"])
    assert "default_copy" in payload["exclude_columns"]


def test_batch_export_retry_reuses_same_export_key(tmp_path, monkeypatch):
    app, _org, _user = _make_app_and_user(tmp_path, csrf_enabled=False)
    client = _login(app.test_client())
    store = Storage(tmp_path, signing_key=app.config["ARTIFACT_SIGNING_KEY"])
    _dataset_id, model_id = _upload_and_train_for_deletion(
        app, client, store, "batch-export-retry-train.csv"
    )

    queued = client.post(
        f"/models/{model_id}/batch-score",
        data={"file": (BytesIO(sample_csv(18)), "batch-export-retry.csv")},
        content_type="multipart/form-data",
    )
    assert queued.status_code == 302
    job_id = queued.headers["Location"].rstrip("/").split("/")[-1]
    stable_export_id = uuid.UUID(job_id).hex
    original_audit = jobs_module.record_audit_event
    failed_once = {"value": False}

    def fail_after_export(session, **kwargs):
        if (
            kwargs.get("action") == "job.succeeded.batch_score"
            and not failed_once["value"]
        ):
            failed_once["value"] = True
            raise TimeoutError("temporary failure committing job completion")
        return original_audit(session, **kwargs)

    monkeypatch.setattr(jobs_module, "record_audit_event", fail_after_export)

    assert run_worker_loop(app.extensions["db"], store, once=True) == 1
    retrying = client.get(f"/api/v1/jobs/{job_id}").get_json()
    assert retrying["status"] == "queued"
    assert retrying["error_code"] == "transient_error"
    assert store.export_path(stable_export_id, ".csv").is_file()

    assert run_worker_loop(app.extensions["db"], store, once=True) == 1
    completed = client.get(f"/api/v1/jobs/{job_id}").get_json()
    assert completed["status"] == "succeeded"
    assert completed["result"]["export_id"] == stable_export_id
    export_files = list(store.exports.glob("*.csv"))
    assert export_files == [store.export_path(stable_export_id, ".csv")]


def test_deleting_dataset_is_reconciled_after_interrupted_storage_cleanup(tmp_path):
    app, _org, _user = _make_app_and_user(tmp_path, csrf_enabled=False)
    client = _login(app.test_client())
    store = Storage(tmp_path, signing_key=app.config["ARTIFACT_SIGNING_KEY"])
    uploaded = client.post(
        "/datasets/upload",
        data={"file": (BytesIO(sample_csv()), "interrupted-delete.csv")},
        content_type="multipart/form-data",
    )
    dataset_id = uploaded.headers["Location"].rstrip("/").split("/")[-1]
    assert store.dataset_dir(dataset_id).is_dir()
    with app.extensions["db"].transaction(immediate=True) as session:
        session.execute(
            "UPDATE datasets SET status = 'deleting' WHERE id = ?",
            (dataset_id,),
        )

    reconciled = reconcile_deleting_resources(app.extensions["db"], store)

    assert reconciled == 1
    assert not store.dataset_dir(dataset_id).exists()
    with app.extensions["db"].transaction() as session:
        row = session.fetchone("SELECT status FROM datasets WHERE id = ?", (dataset_id,))
    assert row["status"] == "deleted"


def test_model_detail_page_survives_missing_champion_feature_importance(tmp_path, monkeypatch):
    import numpy as np
    import pandas as pd

    import bankpropensity.web as web_module
    from bankpropensity.modeling.trainer import train_models

    app, _org, _user = _make_app_and_user(tmp_path, csrf_enabled=False)
    client = _login(app.test_client())
    rng = np.random.default_rng(91)
    labels = np.repeat(["low", "medium", "high"], 70)
    signal = np.repeat([0.0, 1.0, 2.0], 70) + rng.normal(0, 0.4, len(labels))
    frame = pd.DataFrame(
        {
            "signal": signal,
            "balance": rng.normal(1500, 350, len(labels)),
            "region": rng.choice(["north", "south", "west"], len(labels)),
            "risk_grade": labels,
        }
    )
    bundle = train_models(
        frame,
        "risk_grade",
        None,
        task_type="multiclass_classification",
        rf_estimators=25,
    )
    bundle["importance_by_model"].pop(bundle["champion_name"], None)
    metadata = {
        "filename": "risk.csv",
        "target_column": "risk_grade",
        "task_type": "multiclass_classification",
    }
    monkeypatch.setattr(
        web_module,
        "_load_verified_bundle",
        lambda _run_id: (bundle, metadata, {}),
    )

    response = client.get(f"/models/{'a' * 32}")

    assert response.status_code == 200
    assert b"Global feature importance is unavailable" in response.data
    assert bundle["champion_name"].encode() in response.data


def test_workspace_model_promotion_is_exclusive_audited_and_withdrawable(tmp_path):
    app, org, user = _make_app_and_user(tmp_path, csrf_enabled=False, role="owner")
    client = _login(app.test_client())
    store = Storage(tmp_path, signing_key=app.config["ARTIFACT_SIGNING_KEY"])

    _dataset_a, model_a = _upload_and_train_for_deletion(
        app, client, store, "promotion-a.csv"
    )
    promoted_a = client.post(
        f"/models/{model_a}/promotion", data={"action": "promote"}
    )
    assert promoted_a.status_code == 302
    with app.extensions["db"].transaction() as session:
        first = session.fetchone(
            "SELECT is_promoted, promoted_by, promoted_at FROM model_runs "
            "WHERE organization_id = ? AND id = ?",
            (org["id"], model_a),
        )
    assert bool(first["is_promoted"])
    assert first["promoted_by"] == user["id"]
    assert first["promoted_at"] is not None
    assert "WORKSPACE CHAMPION" in client.get("/models").get_data(as_text=True)
    current_champion = client.get("/api/v1/models/promoted").get_json()
    assert current_champion["model_run_id"] == model_a
    assert current_champion["model_version"] == model_a

    _dataset_b, model_b = _upload_and_train_for_deletion(
        app, client, store, "promotion-b.csv"
    )
    promoted_b = client.post(
        f"/models/{model_b}/promotion", data={"action": "promote"}
    )
    assert promoted_b.status_code == 302
    assert client.get("/api/v1/models/promoted").get_json()["model_run_id"] == model_b
    with app.extensions["db"].transaction() as session:
        promoted = session.fetchall(
            "SELECT id FROM model_runs WHERE organization_id = ? AND is_promoted = 1",
            (org["id"],),
        )
    assert promoted == [{"id": model_b}]

    withdrawn = client.post(
        f"/models/{model_b}/promotion", data={"action": "withdraw"}
    )
    assert withdrawn.status_code == 302
    with app.extensions["db"].transaction() as session:
        active = session.scalar(
            "SELECT COUNT(*) FROM model_runs WHERE organization_id = ? AND is_promoted = 1",
            (org["id"],),
        )
        events = session.fetchall(
            "SELECT action FROM audit_events WHERE organization_id = ? "
            "AND action IN ('model.promoted', 'model.promotion_withdrawn') "
            "ORDER BY id",
            (org["id"],),
        )
    assert active == 0
    assert client.get("/api/v1/models/promoted").status_code == 404
    assert [row["action"] for row in events] == [
        "model.promoted",
        "model.promoted",
        "model.promotion_withdrawn",
    ]


def test_only_admin_or_owner_can_promote_a_model(tmp_path):
    app, _org, _user = _make_app_and_user(tmp_path, csrf_enabled=False, role="analyst")
    client = _login(app.test_client())
    store = Storage(tmp_path, signing_key=app.config["ARTIFACT_SIGNING_KEY"])
    _dataset_id, model_id = _upload_and_train_for_deletion(
        app, client, store, "promotion-permission.csv"
    )

    response = client.post(
        f"/models/{model_id}/promotion", data={"action": "promote"}
    )

    assert response.status_code == 403
