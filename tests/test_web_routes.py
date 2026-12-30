"""Authenticated route and async background-job workflow tests."""

import json
import re
import time
from datetime import datetime, timedelta, timezone
from io import BytesIO

import pytest

pytest.importorskip("flask")

from bankpropensity.auth import create_organization, provision_user
from bankpropensity.jobs import cleanup_expired_guest_workspaces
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


def _run_until_job_terminal(app, client, store, job_id, *, max_steps=12):
    """Process queued jobs until the requested job reaches a terminal state."""
    status = None
    for _ in range(max_steps):
        run_worker_loop(app.extensions["db"], store, once=True)
        payload = client.get(f"/api/v1/jobs/{job_id}").get_json()
        status = payload["status"]
        if status in {"succeeded", "failed", "cancelled"}:
            return payload
    raise AssertionError(
        f"Job {job_id} did not finish after {max_steps} worker steps; status={status!r}"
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


def test_upload_automatically_queues_and_executes_supported_analyses(tmp_path):
    app, org, _user = _make_app_and_user(tmp_path, csrf_enabled=False)
    client = _login(app.test_client())
    store = Storage(tmp_path, signing_key=app.config["ARTIFACT_SIGNING_KEY"])

    uploaded = client.post(
        "/datasets/upload",
        data={"file": (BytesIO(sample_csv()), "autonomous-analysis.csv")},
        content_type="multipart/form-data",
    )
    assert uploaded.status_code == 302
    dataset_url = uploaded.headers["Location"]
    dataset_id = dataset_url.rstrip("/").split("/")[-1]

    page = client.get(dataset_url)
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "Analyses started automatically" in html
    assert "Automatic binary classification" in html

    with app.extensions["db"].transaction(org_id=org["id"]) as session:
        rows = session.fetchall(
            "SELECT id, kind, status, dataset_id, payload FROM jobs "
            "WHERE organization_id = ? AND dataset_id = ? ORDER BY created_at, id",
            (org["id"], dataset_id),
        )
    kinds = [row["kind"] for row in rows]
    assert "train" in kinds
    assert "unsupervised_analysis" in kinds
    assert kinds.count("unsupervised_analysis") == 2
    assert all(row["dataset_id"] == dataset_id for row in rows)
    assert all(json.loads(row["payload"]).get("auto_triggered") is True for row in rows)

    completed = {}
    for row in rows:
        completed[row["id"]] = _run_until_job_terminal(
            app, client, store, row["id"], max_steps=8
        )
        assert completed[row["id"]]["status"] == "succeeded"

    refreshed = client.get(dataset_url)
    assert refreshed.status_code == 200
    refreshed_html = refreshed.get_data(as_text=True)
    assert "Succeeded" in refreshed_html
    assert "Automatic record segmentation" in refreshed_html
    assert "Automatic anomaly detection" in refreshed_html


def test_dataset_feature_selector_controls_the_fitted_model(tmp_path):
    app, org, _user = _make_app_and_user(tmp_path, csrf_enabled=False)
    client = _login(app.test_client())
    store = Storage(tmp_path, signing_key=app.config["ARTIFACT_SIGNING_KEY"])
    uploaded = client.post(
        "/datasets/upload",
        data={"file": (BytesIO(sample_csv()), "feature-selection.csv")},
        content_type="multipart/form-data",
    )
    dataset_url = uploaded.headers["Location"]
    dataset_id = dataset_url.rstrip("/").split("/")[-1]
    page = client.get(dataset_url)
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert 'name="include_columns_present" value="yes"' in html
    assert 'name="include_columns"' in html and 'value="age"' in html

    response = client.post(
        f"/datasets/{dataset_id}/train",
        data={
            "target_column": "subscribed",
            "positive_label": "yes",
            "test_size": "0.2",
            "scratch_epochs": "200",
            "rf_estimators": "25",
            "include_columns_present": "yes",
            "include_columns": ["age", "job", "balance"],
        },
    )
    assert response.status_code == 302
    job_id = response.headers["Location"].rstrip("/").split("/")[-1]
    completed = _run_until_job_terminal(app, client, store, job_id, max_steps=12)
    assert completed["status"] == "succeeded"
    bundle = store.load_model(
        completed["result"]["model_run_id"],
        organization_id=org["id"],
        require_signature=True,
    )
    assert set(bundle["input_columns"]) == {"age", "job", "balance"}
    assert "contact" not in bundle["input_columns"]


def test_upload_automatically_detects_and_queues_time_series_forecasts(tmp_path):
    app, org, _user = _make_app_and_user(tmp_path, csrf_enabled=False)
    client = _login(app.test_client())
    rows = ["transaction_date,sales_revenue,region"]
    start = datetime(2024, 1, 1)
    for index in range(90):
        date_value = (start + timedelta(days=index)).date().isoformat()
        revenue = 1200 + (index * 17) % 230 + index * 3
        region = ("north", "south", "west")[index % 3]
        rows.append(f"{date_value},{revenue},{region}")
    upload_bytes = BytesIO("\n".join(rows).encode("utf-8"))

    uploaded = client.post(
        "/datasets/upload",
        data={"file": (upload_bytes, "university-daily-revenue.csv")},
        content_type="multipart/form-data",
    )
    assert uploaded.status_code == 302
    dataset_url = uploaded.headers["Location"]
    dataset_id = dataset_url.rstrip("/").split("/")[-1]

    with app.extensions["db"].transaction(org_id=org["id"]) as session:
        forecasts = session.fetchall(
            "SELECT id, payload, dataset_id FROM jobs "
            "WHERE organization_id = ? AND dataset_id = ? AND kind = 'time_series_forecast'",
            (org["id"], dataset_id),
        )
    assert forecasts
    payload = json.loads(forecasts[0]["payload"])
    assert payload["date_column"] == "transaction_date"
    assert payload["target_column"] == "sales_revenue"
    assert payload["frequency"] == "D"
    assert payload["aggregation"] == "sum"
    assert forecasts[0]["dataset_id"] == dataset_id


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
    job_json = _run_until_job_terminal(app, client, store, job_id)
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
        data={"input_mode": "json", "record_json": '{"age": 38, "balance": 1200, "job": "admin"}'},
    )
    assert score.status_code == 200
    assert b"Largest score influences" in score.data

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
    export_id = batch_json["result"]["export_id"]
    download = client.get(f"/exports/{export_id}")
    assert download.status_code == 200
    assert download.mimetype == "text/csv"
    assert b"propensity_probability" in download.data

    assert client.get(f"/models/{run_id}/report.pdf").data.startswith(b"%PDF-")
    assert client.get(f"/models/{run_id}/metrics.xlsx").data[:2] == b"PK"

    model_card_response = client.get(f"/models/{run_id}/card.json")
    assert model_card_response.status_code == 200
    assert model_card_response.mimetype == "application/json"
    model_card = model_card_response.get_json()
    assert model_card["model"]["model_run_id"] == run_id
    assert model_card["lineage"]["source_dataset_id"] == dataset_id
    assert model_card["reproducibility"]["dataset_fingerprint_sha256"]

    import pandas as pd

    unlabelled_frame = pd.read_csv(BytesIO(sample_csv(80))).drop(columns=["subscribed"])
    unlabelled_buffer = BytesIO(unlabelled_frame.to_csv(index=False).encode())
    unlabelled_drift = client.post(
        f"/models/{run_id}/drift-check",
        data={"file": (unlabelled_buffer, "unlabelled-comparison.csv")},
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )
    assert unlabelled_drift.status_code == 200
    unlabelled_report = unlabelled_drift.get_json()
    assert unlabelled_report["drift"]["summary"]["features_compared"] > 0
    assert unlabelled_report["performance"]["labels_available"] is False

    labelled_drift = client.post(
        f"/models/{run_id}/drift-check",
        data={"file": (BytesIO(sample_csv(80)), "labelled-comparison.csv")},
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )
    assert labelled_drift.status_code == 200
    labelled_report = labelled_drift.get_json()
    assert labelled_report["performance"]["labels_available"] is True
    assert labelled_report["performance"]["evaluation_available"] is True
    assert "roc_auc" in labelled_report["performance"]["metric_deltas_vs_original_holdout"]

    # Model cards and drift checks must remain tenant-scoped like scoring and exports.
    other_org = create_organization(
        app.extensions["db"],
        name="Second Test Organization",
        slug="second-test-organization",
    )
    provision_user(
        app.extensions["db"],
        organization_id=other_org["id"],
        email="owner@second.test",
        password="SecondTenant!12345",
        display_name="Second Tenant Owner",
        role="owner",
    )
    other_client = app.test_client()
    _login(
        other_client,
        email="owner@second.test",
        password="SecondTenant!12345",
    )
    assert other_client.get(f"/models/{run_id}/card.json").status_code == 404
    assert other_client.post(f"/models/{run_id}/drift-check").status_code == 404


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


def test_alternative_target_requires_confirmation_and_excludes_secondary_outcome_by_default(
    tmp_path,
):
    app, org, _user = _make_app_and_user(tmp_path, csrf_enabled=False)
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
    completed_job = _run_until_job_terminal(app, client, store, job_id)
    assert completed_job["status"] == "succeeded"
    run_id = completed_job["result"]["model_run_id"]
    model_page = client.get(f"/models/{run_id}")
    assert model_page.status_code == 200
    bundle = store.load_model(
        run_id,
        organization_id=org["id"],
        require_signature=True,
    )
    # The previous subscription outcome is not assumed to exist at scoring time.
    # The ordinary customer features remain available; explicit inclusion is covered
    # by the trainer-level override test.
    assert {"age", "balance", "job"} <= set(bundle["input_columns"])
    assert "subscribed" not in bundle["input_columns"]
    assert "subscribed" in bundle["excluded_secondary_outcome_columns"]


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
    result = _run_until_job_terminal(app, client, store, job_id)
    assert result["status"] == "succeeded"
    return dataset_id, result["result"]["model_run_id"]


def test_dataset_and_model_deletion_state_transitions_are_valid(tmp_path):
    app, _org, _user = _make_app_and_user(tmp_path, csrf_enabled=False)
    client = _login(app.test_client())
    store = Storage(tmp_path, signing_key=app.config["ARTIFACT_SIGNING_KEY"])

    _dataset_id, model_id = _upload_and_train_for_deletion(
        app, client, store, "delete-model.csv"
    )
    model_deleted = client.post(f"/models/{model_id}/delete")
    assert model_deleted.status_code == 302
    with app.extensions["db"].transaction() as session:
        model = session.fetchone("SELECT status FROM model_runs WHERE id = ?", (model_id,))
    assert model["status"] == "deleted"

    dataset_id_2, model_id_2 = _upload_and_train_for_deletion(
        app, client, store, "delete-dataset.csv"
    )
    dataset_deleted = client.post(f"/datasets/{dataset_id_2}/delete")
    assert dataset_deleted.status_code == 302
    with app.extensions["db"].transaction() as session:
        dataset = session.fetchone("SELECT status FROM datasets WHERE id = ?", (dataset_id_2,))
        model = session.fetchone("SELECT status FROM model_runs WHERE id = ?", (model_id_2,))
    assert dataset["status"] == "deleted"
    assert model["status"] == "deleted"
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



def test_upload_and_train_succeeds_when_some_outcome_labels_are_missing(tmp_path):
    import pandas as pd

    app, _org, _user = _make_app_and_user(tmp_path, csrf_enabled=False)
    client = _login(app.test_client())
    store = Storage(tmp_path, signing_key=app.config["ARTIFACT_SIGNING_KEY"])
    frame = pd.read_csv(BytesIO(sample_csv()))
    missing_positions = list(range(0, len(frame), 20))
    frame.loc[missing_positions, "subscribed"] = None

    uploaded = client.post(
        "/datasets/upload",
        data={
            "file": (
                BytesIO(frame.to_csv(index=False).encode()),
                "campaign-with-unlabelled-rows.csv",
            )
        },
        content_type="multipart/form-data",
    )
    assert uploaded.status_code == 302
    dataset_url = uploaded.headers["Location"]
    dataset_page = client.get(dataset_url).get_data(as_text=True)
    assert (
        f"{len(missing_positions)} rows with missing/blank targets will be omitted"
        in dataset_page
    )

    dataset_id = dataset_url.rstrip("/").split("/")[-1]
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

    job = _run_until_job_terminal(app, client, store, job_id)

    assert job["status"] == "succeeded"
    assert job["result"]["target_rows_used"] == len(frame) - len(missing_positions)
    assert job["result"]["target_rows_dropped"] == len(missing_positions)

    model_id = job["result"]["model_run_id"]
    model_page = client.get(f"/models/{model_id}")
    assert model_page.status_code == 200
    assert b"Rows without a usable target were excluded" in model_page.data
    assert str(len(missing_positions)).encode() in model_page.data
