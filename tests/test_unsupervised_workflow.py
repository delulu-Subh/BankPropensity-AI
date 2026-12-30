from io import BytesIO
from pathlib import Path

import numpy as np
import pandas as pd
from openpyxl import load_workbook


def _analysis_frame(rows_per_segment: int = 60) -> pd.DataFrame:
    rng = np.random.default_rng(73)
    segment = np.repeat([0, 1], rows_per_segment)
    return pd.DataFrame(
        {
            "customer_id": [f"C-{index:04d}" for index in range(len(segment))],
            "balance": np.where(
                segment == 0,
                rng.normal(500, 60, len(segment)),
                rng.normal(8_000, 450, len(segment)),
            ),
            "tenure": np.where(
                segment == 0,
                rng.normal(2, 0.4, len(segment)),
                rng.normal(12, 1.2, len(segment)),
            ),
            "region": np.where(segment == 0, "north", "south"),
            "gender": rng.choice(["female", "male"], len(segment)),
            "outcome": np.where(segment == 0, "no", "yes"),
        }
    )


def _make_app(tmp_path: Path):
    from bankpropensity.web import create_app

    return create_app(
        {
            "TESTING": True,
            "CSRF_ENABLED": False,
            "SECRET_KEY": "a" * 48,
            "ARTIFACT_SIGNING_KEY": "b" * 48,
            "DATA_ROOT": tmp_path,
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'unsupervised.db').as_posix()}",
        }
    )


def _login(client, email: str, password: str) -> None:
    response = client.post("/login", data={"email": email, "password": password})
    assert response.status_code == 302


def test_unsupervised_dataset_job_runs_and_download_is_tenant_scoped(tmp_path):
    from bankpropensity.auth import create_organization, provision_user
    from bankpropensity.storage import Storage
    from bankpropensity.worker import run_worker_loop

    app = _make_app(tmp_path)
    db = app.extensions["db"]
    org_a = create_organization(db, name="Segment Org A", slug="segment-org-a")
    org_b = create_organization(db, name="Segment Org B", slug="segment-org-b")
    provision_user(
        db,
        organization_id=org_a["id"],
        email="analyst@segment-a.test",
        password="SegmentAlpha!123",
        display_name="Segment Analyst",
        role="analyst",
    )
    provision_user(
        db,
        organization_id=org_b["id"],
        email="owner@segment-b.test",
        password="SegmentBeta!1234",
        display_name="Other Tenant",
        role="owner",
    )

    client_a = app.test_client()
    _login(client_a, "analyst@segment-a.test", "SegmentAlpha!123")
    upload = client_a.post(
        "/datasets/upload",
        data={"file": (BytesIO(_analysis_frame().to_csv(index=False).encode()), "segments.csv")},
        content_type="multipart/form-data",
    )
    assert upload.status_code == 302
    dataset_id = upload.headers["Location"].rstrip("/").split("/")[-1]

    detail = client_a.get(f"/datasets/{dataset_id}")
    assert detail.status_code == 200
    assert b"Discover customer segments and anomalies" in detail.data

    job_response = client_a.post(
        f"/datasets/{dataset_id}/unsupervised",
        data={
            "analysis_method": "kmeans",
            "cluster_count": "2",
            "contamination": "0.05",
            "idempotency_key": "unsupervised-segmentation-request-1",
        },
    )
    assert job_response.status_code == 302
    job_id = job_response.headers["Location"].rstrip("/").split("/")[-1]

    duplicate_response = client_a.post(
        f"/datasets/{dataset_id}/unsupervised",
        data={
            "analysis_method": "kmeans",
            "cluster_count": "2",
            "contamination": "0.05",
            "idempotency_key": "unsupervised-segmentation-request-1",
        },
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
    assert result["analysis_method"] == "kmeans"
    assert result["rows_analyzed"] == len(_analysis_frame())
    assert result["cluster_count"] == 2
    assert result["feature_count"] == 3
    assert result["cluster_stability"]["method"] == "adjusted_rand_index"
    assert result["cluster_stability"]["refit_count"] == 3
    assert -1.0 <= result["cluster_stability"]["mean_score"] <= 1.0

    downloaded = client_a.get(f"/exports/{result['export_id']}")
    assert downloaded.status_code == 200
    workbook = load_workbook(BytesIO(downloaded.data), read_only=True, data_only=True)
    assert workbook.sheetnames == ["Overview", "Cluster Summary", "Scored Records"]
    overview_rows = list(workbook["Overview"].values)
    assert any(row[0] == "Cluster Stability" for row in overview_rows)
    job_page = client_a.get(f"/jobs/{job_id}").get_data(as_text=True)
    assert "Initialization stability" in job_page
    assert "adjusted Rand index" in job_page

    client_b = app.test_client()
    _login(client_b, "owner@segment-b.test", "SegmentBeta!1234")
    assert client_b.get(f"/jobs/{job_id}").status_code == 404
    assert client_b.get(f"/exports/{result['export_id']}").status_code == 404


def test_viewer_cannot_enqueue_unsupervised_analysis(tmp_path):
    from bankpropensity.auth import create_organization, provision_user

    app = _make_app(tmp_path)
    db = app.extensions["db"]
    organization = create_organization(
        db,
        name="Read Only Org",
        slug="read-only-unsupervised",
    )
    provision_user(
        db,
        organization_id=organization["id"],
        email="viewer@readonly.test",
        password="ReadOnlyViewer!123",
        display_name="Read Only",
        role="viewer",
    )
    client = app.test_client()
    _login(client, "viewer@readonly.test", "ReadOnlyViewer!123")
    assert client.post(
        "/datasets/00000000000000000000000000000000/unsupervised",
        data={"analysis_method": "kmeans"},
    ).status_code == 403


def test_anomaly_summary_compares_isolation_forest_with_robust_numeric_baseline():
    import numpy as np
    import pandas as pd

    from bankpropensity.modeling.unsupervised import run_unsupervised_analysis

    rng = np.random.default_rng(93)
    frame = pd.DataFrame({
        "amount": rng.normal(100.0, 5.0, 120),
        "visits": rng.normal(4.0, 1.0, 120),
        "region": np.where(np.arange(120) % 2, "north", "south"),
    })
    frame.loc[[3, 17, 49], "amount"] = [450.0, -300.0, 800.0]
    summary, workbook = run_unsupervised_analysis(
        frame, method="isolation_forest", contamination=0.05
    )

    assert summary["baseline_comparison"]["available"] is True
    assert summary["baseline_comparison"]["method"] == (
        "max_absolute_median_mad_robust_z_score"
    )
    assert 0.0 <= summary["baseline_comparison"]["top_k_overlap_pct"] <= 100.0
    assert summary["lof_comparison"]["available"] is True
    assert "elliptic_envelope_comparison" in summary
    workbook_file = load_workbook(BytesIO(workbook), read_only=True, data_only=True)
    overview_rows = list(workbook_file["Overview"].values)
    assert any(row[0] == "Lof Comparison" for row in overview_rows)
    assert any(row[0] == "Elliptic Envelope Comparison" for row in overview_rows)
    assert workbook.startswith(b"PK")



def test_anomaly_summary_compares_isolation_forest_with_local_outlier_factor():
    import numpy as np
    import pandas as pd

    from bankpropensity.modeling.unsupervised import run_unsupervised_analysis

    rng = np.random.default_rng(2026)
    frame = pd.DataFrame({
        "metric_x": rng.normal(100.0, 5.0, 180),
        "metric_y": rng.normal(7.0, 1.5, 180),
        "region": np.where(np.arange(180) % 2, "north", "south"),
    })
    frame.loc[[5, 33, 121], "metric_x"] = [500.0, -250.0, 650.0]
    summary, workbook = run_unsupervised_analysis(
        frame, method="isolation_forest", contamination=0.05
    )

    comparison = summary["lof_comparison"]
    assert comparison["available"] is True
    assert comparison["comparison_sample_rows"] == len(frame)
    assert comparison["n_neighbors"] <= 35
    assert 0.0 <= comparison["top_k_overlap_pct"] <= 100.0
    covariance = summary["elliptic_envelope_comparison"]
    assert covariance["available"] is True, covariance
    assert covariance["method"] == "elliptic_envelope_robust_covariance"
    assert covariance["comparison_sample_rows"] == len(frame)
    assert 0.0 <= covariance["top_k_overlap_pct"] <= 100.0
    assert workbook.startswith(b"PK")

