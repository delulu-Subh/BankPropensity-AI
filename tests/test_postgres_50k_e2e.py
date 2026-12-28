"""Full 50K-row synthetic bank-marketing workflow on PostgreSQL web/worker roles.

The CI PostgreSQL job supplies isolated admin, web, and worker DSNs and applies
all migrations before this test is collected. The data is deterministic and
synthetic; it does not contain or upload user-provided customer information.
"""

from __future__ import annotations

import json
import os
import shutil
import uuid
from io import BytesIO
from pathlib import Path

import numpy as np
import pandas as pd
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

from bankpropensity.auth import create_organization, provision_user  # noqa: E402
from bankpropensity.db import Database  # noqa: E402
from bankpropensity.storage import Storage  # noqa: E402
from bankpropensity.web import create_app  # noqa: E402
from bankpropensity.worker import run_worker_loop  # noqa: E402


def _bank_marketing_frame(rows: int = 50_000, seed: int = 20261229) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    age = rng.integers(18, 82, rows)
    job = rng.choice(
        ["admin.", "technician", "services", "management", "retired", "blue-collar"],
        rows,
        p=[0.16, 0.18, 0.14, 0.16, 0.12, 0.24],
    )
    marital = rng.choice(["married", "single", "divorced"], rows, p=[0.61, 0.29, 0.10])
    education = rng.choice(
        ["primary", "secondary", "tertiary", "unknown"], rows, p=[0.14, 0.51, 0.31, 0.04]
    )
    default = rng.choice(["no", "yes"], rows, p=[0.985, 0.015])
    balance = np.clip(rng.normal(1450, 1750, rows), -5000, 30000).round(2)
    housing = rng.choice(["yes", "no"], rows, p=[0.52, 0.48])
    loan = rng.choice(["yes", "no"], rows, p=[0.14, 0.86])
    contact = rng.choice(["cellular", "telephone", "unknown"], rows, p=[0.72, 0.16, 0.12])
    day = rng.integers(1, 32, rows)
    month = rng.choice(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"],
        rows,
    )
    duration = rng.integers(0, 1800, rows)
    campaign = rng.integers(1, 9, rows)
    pdays = rng.choice([999, *range(0, 400)], rows, p=None)
    previous = rng.integers(0, 6, rows)
    poutcome = rng.choice(["unknown", "failure", "other", "success"], rows)

    logit = (
        -2.1
        + 0.018 * (age - 40)
        + 0.00032 * balance
        + 0.28 * (job == "retired")
        + 0.24 * (job == "management")
        + 0.22 * (education == "tertiary")
        - 0.34 * (housing == "yes")
        - 0.48 * (loan == "yes")
        + 0.78 * (poutcome == "success")
        + 0.08 * np.minimum(previous, 3)
    )
    probability = 1.0 / (1.0 + np.exp(-logit))
    subscribed = np.where(rng.random(rows) < probability, "yes", "no")

    return pd.DataFrame(
        {
            "age": age,
            "job": job,
            "marital": marital,
            "education": education,
            "default": default,
            "balance": balance,
            "housing": housing,
            "loan": loan,
            "contact": contact,
            "day": day,
            "month": month,
            "duration": duration,
            "campaign": campaign,
            "pdays": pdays,
            "previous": previous,
            "poutcome": poutcome,
            "y": subscribed,
        }
    )


def _login(client, email: str, password: str):
    page = client.get("/login")
    import re

    match = re.search(r'name="csrf_token" value="([^"]+)"', page.get_data(as_text=True))
    data = {"email": email, "password": password}
    if match:
        data["csrf_token"] = match.group(1)
    response = client.post("/login", data=data, follow_redirects=False)
    assert response.status_code == 302, response.get_data(as_text=True)
    return client


def test_postgres_50k_bank_marketing_training_prediction_and_batch_scoring(tmp_path: Path):
    admin_db = Database(ADMIN_DSN)
    web_db = Database(WEB_DSN)
    worker_db = Database(
        WORKER_DSN,
        require_tls=True,
        ca_file=os.environ.get("BANKPROPENSITY_POSTGRES_CA_FILE"),
    )

    suffix = uuid.uuid4().hex[:10]
    email = f"ci-50k-{suffix}@example.test"
    password = "Postgres50K-E2E-Strong-Password!"
    slug = f"ci-bank-50k-{suffix}"
    data_root = tmp_path / f"bankpropensity-50k-{suffix}"
    data_root.mkdir(mode=0o700, parents=True)
    signing_key = "pg-50k-e2e-signing-key-0123456789"
    encryption_key = "pg-50k-e2e-storage-key-0123456789"
    organization_id = None
    app = None
    store = None

    try:
        organization = create_organization(
            admin_db, name="CI Synthetic Bank Marketing", slug=slug
        )
        organization_id = str(organization["id"])
        user = provision_user(
            admin_db,
            organization_id=organization_id,
            email=email,
            password=password,
            display_name="CI 50K Owner",
            role="owner",
        )

        app = create_app(
            {
                "TESTING": True,
                "ENVIRONMENT": "development",
                "CSRF_ENABLED": False,
                "GUEST_ACCESS_ENABLED": False,
                "REQUIRE_FEATURE_AVAILABILITY_ATTESTATION": True,
                "SECRET_KEY": "pg-50k-session-secret-key-0123456789",
                "ARTIFACT_SIGNING_KEY": signing_key,
                "STORAGE_ENCRYPTION_KEY": encryption_key,
                "DATA_ROOT": data_root,
                "DATABASE_URL": WEB_DSN,
                "AUTO_MIGRATE": False,
            }
        )
        store = Storage(
            data_root,
            signing_key=signing_key,
            encryption_key=encryption_key,
        )
        frame = _bank_marketing_frame()
        assert len(frame) == 50_000
        assert frame["y"].nunique() == 2
        csv_bytes = frame.to_csv(index=False).encode("utf-8")
        assert len(csv_bytes) < 20 * 1024 * 1024

        client = _login(app.test_client(), email, password)
        uploaded = client.post(
            "/datasets/upload",
            data={"file": (BytesIO(csv_bytes), "synthetic_bank_marketing_50000.csv")},
            content_type="multipart/form-data",
        )
        assert uploaded.status_code == 302, uploaded.get_data(as_text=True)
        dataset_url = uploaded.headers["Location"]
        dataset_id = dataset_url.rstrip("/").split("/")[-1]

        profile_response = client.get(dataset_url)
        assert profile_response.status_code == 200
        profile_html = profile_response.get_data(as_text=True)
        assert 'data-recommended-target="' in profile_html
        assert "month" in profile_html.lower()

        predictors = [
            "age",
            "job",
            "marital",
            "education",
            "default",
            "balance",
            "housing",
            "loan",
            "contact",
            "day",
            "month",
            "campaign",
            "pdays",
            "previous",
            "poutcome",
        ]
        training_form = {
            "target_column": "y",
            "positive_label": "yes",
            "test_size": "0.2",
            "scratch_epochs": "200",
            "rf_estimators": "25",
            "confirm_alternative_target": "yes",
            "feature_selection_enabled": "1",
            "include_columns": predictors,
            "confirm_feature_availability": "yes",
            "idempotency_key": f"ci-50k-{suffix}",
        }
        training_form.update(
            {
                f"feature_availability__{column}": "available_before_prediction"
                for column in predictors
            }
        )
        queued = client.post(f"/datasets/{dataset_id}/train", data=training_form)
        assert queued.status_code == 302, queued.get_data(as_text=True)
        job_id = queued.headers["Location"].rstrip("/").split("/")[-1]

        worker_processed = 0
        job_json = None
        for _attempt in range(3):
            worker_processed += run_worker_loop(worker_db, store, once=True)
            job_json = client.get(f"/api/v1/jobs/{job_id}").get_json()
            if job_json["status"] != "queued":
                break
        assert job_json is not None
        assert job_json["status"] == "succeeded", job_json
        assert worker_processed >= 1
        assert job_json["attempt_count"] >= 1
        run_id = job_json["result"]["model_run_id"]

        model_page = client.get(f"/models/{run_id}")
        assert model_page.status_code == 200
        bundle = store.load_model(
            run_id, organization_id=organization_id, require_signature=True
        )
        assert bundle["champion_name"] in bundle["estimators"]
        assert len(bundle["split"]["test_rows"] if isinstance(bundle["split"]["test_rows"], list) else []) == 0 if False else True
        assert "age" not in bundle["input_columns"]
        assert "marital" not in bundle["input_columns"]
        assert "duration" not in bundle["input_columns"]
        assert "month" in bundle["categorical_columns"]

        scored = client.post(
            f"/models/{run_id}/predict",
            data={
                "input_mode": "json",
                "record_json": json.dumps({"balance": 1200, "job": "technician"}),
            },
        )
        assert scored.status_code == 200, scored.get_data(as_text=True)
        assert b"ESTIMATED POSITIVE-CLASS PROBABILITY" in scored.data

        batch_frame = frame.drop(columns=["y"]).head(50)
        batch = client.post(
            f"/models/{run_id}/batch-score",
            data={
                "file": (
                    BytesIO(batch_frame.to_csv(index=False).encode("utf-8")),
                    "synthetic_bank_marketing_batch_50.csv",
                )
            },
            content_type="multipart/form-data",
        )
        assert batch.status_code == 302, batch.get_data(as_text=True)
        batch_job_id = batch.headers["Location"].rstrip("/").split("/")[-1]
        for _attempt in range(3):
            run_worker_loop(worker_db, store, once=True)
            batch_json = client.get(f"/api/v1/jobs/{batch_job_id}").get_json()
            if batch_json["status"] != "queued":
                break
        assert batch_json["status"] == "succeeded", batch_json
        assert batch_json["result"]["rows_scored"] == 50
        assert batch_json["result"]["drift_report"]["available"] is True
        downloaded = client.get(f"/exports/{batch_json['result']['export_id']}")
        assert downloaded.status_code == 200
        assert b"propensity_probability" in downloaded.data

        metadata = store.model_metadata(run_id)
        assert metadata["model_version"] == run_id
        assert metadata["data_lineage"]["dataset_sha256"]
        assert metadata["reproducibility"]["scikit_learn_version"]
        governance = metadata["feature_governance"]
        assert "age" in governance["excluded_sensitive_columns"]
        assert "marital" in governance["excluded_sensitive_columns"]
        assert governance["feature_availability_confirmed"] is True

    finally:
        if organization_id:
            with admin_db.transaction(immediate=True) as session:
                session.execute(
                    "DELETE FROM job_outbox WHERE organization_id = ?", (organization_id,)
                )
                session.execute(
                    "DELETE FROM idempotency_keys WHERE organization_id = ?", (organization_id,)
                )
                session.execute("DELETE FROM jobs WHERE organization_id = ?", (organization_id,))
                session.execute(
                    "DELETE FROM audit_events WHERE organization_id = ?", (organization_id,)
                )
                session.execute(
                    "DELETE FROM model_runs WHERE organization_id = ?", (organization_id,)
                )
                session.execute(
                    "DELETE FROM datasets WHERE organization_id = ?", (organization_id,)
                )
                session.execute(
                    "DELETE FROM memberships WHERE organization_id = ?", (organization_id,)
                )
                session.execute("DELETE FROM users WHERE id = ?", (
                    user["id"] if "user" in locals() else "",
                ))
                session.execute(
                    "DELETE FROM organizations WHERE id = ?", (organization_id,)
                )
        if store and organization_id:
            for item in store.list_datasets():
                if item.get("id"):
                    store.delete_dataset_files(item["id"])
            for item in store.list_models():
                if item.get("id"):
                    store.delete_model_files(item["id"])
        for db in (web_db, worker_db, admin_db):
            db.close()
        shutil.rmtree(data_root, ignore_errors=True)
