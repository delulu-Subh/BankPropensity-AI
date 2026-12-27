"""Authenticated route and async background-job workflow tests."""

import re
from io import BytesIO

import pytest

pytest.importorskip("flask")

from bankpropensity.auth import create_organization, provision_user
from bankpropensity.storage import Storage, new_id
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
    assert "Recommended prediction target: subscribed" in html
    # Regression assertion: column profile table MUST render all 5 column rows.
    assert html.count("<td><b>") == 5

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


def test_dataset_and_model_deletion_allow_the_deleting_transition(tmp_path):
    app, org, user = _make_app_and_user(tmp_path, csrf_enabled=False)
    client = _login(app.test_client())

    for filename, delete_kind in (
        ('delete-dataset.csv', 'dataset'),
        ('delete-model.csv', 'model'),
    ):
        uploaded = client.post(
            '/datasets/upload',
            data={'file': (BytesIO(sample_csv()), filename)},
            content_type='multipart/form-data',
        )
        assert uploaded.status_code == 302
        dataset_id = uploaded.headers['Location'].rstrip('/').split('/')[-1]
        model_id = new_id()
        with app.extensions['db'].transaction(
            org_id=org['id'], user_id=user['id'], immediate=True
        ) as session:
            session.execute(
                'INSERT INTO model_runs '
                '(id, organization_id, dataset_id, created_by, status, created_at) '
                "VALUES (?, ?, ?, ?, 'succeeded', ?)",
                (model_id, org['id'], dataset_id, user['id'], '2026-12-27T00:00:00+00:00'),
            )

        if delete_kind == 'dataset':
            response = client.post(f'/datasets/{dataset_id}/delete')
            assert response.status_code == 302
            with app.extensions['db'].transaction(org_id=org['id']) as session:
                assert session.scalar(
                    'SELECT status FROM datasets WHERE organization_id = ? AND id = ?',
                    (org['id'], dataset_id),
                ) == 'deleted'
                assert session.scalar(
                    'SELECT status FROM model_runs WHERE organization_id = ? AND id = ?',
                    (org['id'], model_id),
                ) == 'deleted'
        else:
            response = client.post(f'/models/{model_id}/delete')
            assert response.status_code == 302
            with app.extensions['db'].transaction(org_id=org['id']) as session:
                assert session.scalar(
                    'SELECT status FROM model_runs WHERE organization_id = ? AND id = ?',
                    (org['id'], model_id),
                ) == 'deleted'
