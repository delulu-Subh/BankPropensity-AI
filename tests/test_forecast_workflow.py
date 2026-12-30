import json
from datetime import date, timedelta
from io import BytesIO

import numpy as np
import pandas as pd
from openpyxl import load_workbook


def _forecast_frame(rows: int = 90):
    start = date(2025, 1, 1)
    index = np.arange(rows, dtype=float)
    sales = (
        300.0
        + 1.5 * index
        + 18.0 * np.sin(2.0 * np.pi * index / 7.0)
    )
    return {
        "event_date": [
            (start + timedelta(days=int(position))).isoformat()
            for position in index
        ],
        "sales": sales,
        "store": ["north" if position % 2 == 0 else "south" for position in index],
    }


def _make_app(tmp_path):
    from bankpropensity.web import create_app

    return create_app(
        {
            "TESTING": True,
            "CSRF_ENABLED": False,
            "SECRET_KEY": "a" * 48,
            "ARTIFACT_SIGNING_KEY": "b" * 48,
            "DATA_ROOT": tmp_path,
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'forecast.db').as_posix()}",
        }
    )


def _login(client, email: str, password: str) -> None:
    response = client.post("/login", data={"email": email, "password": password})
    assert response.status_code == 302


def test_forecast_job_runs_and_export_download_is_tenant_scoped(tmp_path):
    from bankpropensity.auth import create_organization, provision_user
    from bankpropensity.storage import Storage
    from bankpropensity.worker import run_worker_loop

    app = _make_app(tmp_path)
    db = app.extensions["db"]
    org_a = create_organization(db, name="Forecast Org A", slug="forecast-org-a")
    org_b = create_organization(db, name="Forecast Org B", slug="forecast-org-b")
    provision_user(
        db,
        organization_id=org_a["id"],
        email="forecast@org-a.test",
        password="ForecastAlpha!123",
        display_name="Forecast Analyst",
        role="analyst",
    )
    provision_user(
        db,
        organization_id=org_b["id"],
        email="owner@forecast-b.test",
        password="ForecastBeta!1234",
        display_name="Other Tenant",
        role="owner",
    )

    client_a = app.test_client()
    _login(client_a, "forecast@org-a.test", "ForecastAlpha!123")
    upload = client_a.post(
        "/datasets/upload",
        data={
            "file": (
                BytesIO(
                    pd.DataFrame(_forecast_frame()).to_csv(index=False).encode()
                ),
                "daily_sales.csv",
            )
        },
        content_type="multipart/form-data",
    )
    assert upload.status_code == 302
    dataset_id = upload.headers["Location"].rstrip("/").split("/")[-1]

    detail = client_a.get(f"/datasets/{dataset_id}")
    assert detail.status_code == 200
    assert b"Forecast a metric over time" in detail.data
    assert b"three expanding-window backtests" in detail.data

    request_data = {
        "date_column": "event_date",
        "target_column": "sales",
        "frequency": "D",
        "aggregation": "sum",
        "horizon": "7",
        "idempotency_key": "daily-sales-forecast-request-1",
    }
    job_response = client_a.post(
        f"/datasets/{dataset_id}/forecast",
        data=request_data,
    )
    assert job_response.status_code == 302
    job_id = job_response.headers["Location"].rstrip("/").split("/")[-1]

    duplicate_response = client_a.post(
        f"/datasets/{dataset_id}/forecast",
        data=request_data,
    )
    assert duplicate_response.status_code == 302
    assert duplicate_response.headers["Location"].endswith(job_id)

    store = Storage(tmp_path, signing_key=app.config["ARTIFACT_SIGNING_KEY"])
    for _ in range(12):
        job_status = client_a.get(f"/api/v1/jobs/{job_id}").get_json()
        if job_status["status"] in {"succeeded", "failed", "cancelled"}:
            break
        run_worker_loop(db, store, once=True)
    job_status = client_a.get(f"/api/v1/jobs/{job_id}").get_json()
    assert job_status["status"] == "succeeded"
    result = job_status["result"]
    assert result["forecast_method"] in {
        "Last value baseline",
        "Ridge autoregression",
        "Seasonal naive baseline",
    }
    assert result["date_column"] == "event_date"
    assert result["target_column"] == "sales"
    assert result["frequency"] == "D"
    assert result["horizon"] == 7
    assert result["backtest_folds"] == 3
    assert result["mae"] >= 0
    assert result["rmse"] >= 0
    assert result["smape_pct"] >= 0

    job_page = client_a.get(f"/jobs/{job_id}")
    assert job_page.status_code == 200
    assert b"FORECAST HORIZON" in job_page.data
    assert b"Forecast uncertainty" in job_page.data

    downloaded = client_a.get(f"/exports/{result['export_id']}")
    assert downloaded.status_code == 200
    workbook = load_workbook(BytesIO(downloaded.data), read_only=True, data_only=True)
    assert workbook.sheetnames == [
        "Overview",
        "Historical Series",
        "Backtest",
        "Model Comparison",
        "Forecast",
    ]
    forecast_rows = list(workbook["Forecast"].iter_rows(values_only=True))
    assert len(forecast_rows) == 8

    client_b = app.test_client()
    _login(client_b, "owner@forecast-b.test", "ForecastBeta!1234")
    assert client_b.get(f"/jobs/{job_id}").status_code == 404
    assert client_b.get(f"/exports/{result['export_id']}").status_code == 404


def test_forecast_route_rejects_non_numeric_targets_and_invalid_horizons(tmp_path):
    from bankpropensity.auth import create_organization, provision_user
    from bankpropensity.data.profiling import profile_dataset
    from bankpropensity.storage import Storage, new_id

    app = _make_app(tmp_path)
    db = app.extensions["db"]
    organization = create_organization(
        db,
        name="Forecast Validation",
        slug="forecast-validation",
    )
    user = provision_user(
        db,
        organization_id=organization["id"],
        email="validation@forecast.test",
        password="ForecastValidate!123",
        display_name="Validation Analyst",
        role="analyst",
    )
    client = app.test_client()
    _login(client, "validation@forecast.test", "ForecastValidate!123")

    frame = pd.DataFrame(_forecast_frame())
    dataset_id = new_id()
    profile = profile_dataset(frame)
    store = Storage(tmp_path, signing_key=app.config["ARTIFACT_SIGNING_KEY"])
    metadata = {
        "schema_version": 2,
        "filename": "validation.csv",
        "extension": ".csv",
        "created_at": "2026-01-01T00:00:00+00:00",
        "rows": len(frame),
        "columns_count": len(frame.columns),
        "organization_id": organization["id"],
        "profile": profile,
    }
    store.save_dataset(frame, metadata, dataset_id=dataset_id)
    saved = store.dataset_metadata(dataset_id)
    with db.transaction(org_id=organization["id"], user_id=user["id"], immediate=True) as session:
        session.execute(
            "INSERT INTO datasets "
            "(id, organization_id, created_by, filename, extension, object_key, metadata, "
            "metadata_schema_version, row_count, column_count, size_bytes, sha256, status, "
            "created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 2, ?, ?, ?, ?, 'ready', ?)",
            (
                dataset_id,
                organization["id"],
                user["id"],
                "validation.csv",
                ".csv",
                f"datasets/{dataset_id}/data.csv",
                json.dumps(saved),
                len(frame),
                len(frame.columns),
                saved.get("size_bytes", 0),
                saved.get("sha256"),
                "2026-01-01T00:00:00+00:00",
            ),
        )

    invalid_target = client.post(
        f"/datasets/{dataset_id}/forecast",
        data={
            "date_column": "event_date",
            "target_column": "store",
            "frequency": "D",
            "aggregation": "sum",
            "horizon": "7",
        },
    )
    assert invalid_target.status_code == 400

    invalid_horizon = client.post(
        f"/datasets/{dataset_id}/forecast",
        data={
            "date_column": "event_date",
            "target_column": "sales",
            "frequency": "D",
            "aggregation": "sum",
            "horizon": "25",
        },
    )
    assert invalid_horizon.status_code == 400



def test_forecast_preflight_rejects_long_gaps_without_creating_jobs(tmp_path):
    from bankpropensity.auth import create_organization, provision_user

    app = _make_app(tmp_path)
    db = app.extensions["db"]
    organization = create_organization(
        db,
        name="Forecast Gap Validation",
        slug="forecast-gap-validation",
    )
    provision_user(
        db,
        organization_id=organization["id"],
        email="gap-validation@forecast.test",
        password="ForecastGapValidate!123",
        display_name="Forecast Gap Analyst",
        role="analyst",
    )
    client = app.test_client()
    _login(client, "gap-validation@forecast.test", "ForecastGapValidate!123")

    frame = pd.DataFrame(_forecast_frame(90))
    frame.loc[30:44, "sales"] = np.nan
    upload = client.post(
        "/datasets/upload",
        data={
            "file": (
                BytesIO(frame.to_csv(index=False).encode()),
                "gapped_daily_sales.csv",
            )
        },
        content_type="multipart/form-data",
    )
    assert upload.status_code == 302
    dataset_id = upload.headers["Location"].rstrip("/").split("/")[-1]

    # Upload-triggered analysis must not enqueue a forecast that the worker
    # will inevitably reject because of a long interior gap.
    with db.transaction(org_id=organization["id"]) as session:
        automatic_forecasts = int(
            session.scalar(
                "SELECT COUNT(*) FROM jobs WHERE organization_id = ? "
                "AND kind = 'time_series_forecast'",
                (organization["id"],),
            )
            or 0
        )
    assert automatic_forecasts == 0

    # The manual route must return a validation response synchronously rather
    # than creating a doomed background job.
    response = client.post(
        f"/datasets/{dataset_id}/forecast",
        data={
            "date_column": "event_date",
            "target_column": "sales",
            "frequency": "D",
            "aggregation": "sum",
            "horizon": "7",
        },
    )
    assert response.status_code == 400

    with db.transaction(org_id=organization["id"]) as session:
        total_forecasts = int(
            session.scalar(
                "SELECT COUNT(*) FROM jobs WHERE organization_id = ? "
                "AND kind = 'time_series_forecast'",
                (organization["id"],),
            )
            or 0
        )
    assert total_forecasts == 0
