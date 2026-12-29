from io import BytesIO

from bankpropensity.auth import create_organization, provision_user
from bankpropensity.web import create_app


def test_consolidated_dataset_report_download_is_authorized_and_audited(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "CSRF_ENABLED": False,
            "SECRET_KEY": "test-secret-key-with-at-least-32-bytes",
            "ARTIFACT_SIGNING_KEY": "test-signing-key-with-at-least-32-bytes",
            "DATA_ROOT": tmp_path,
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'report.db').as_posix()}",
        }
    )
    db = app.extensions["db"]
    org = create_organization(db, name="Report Workspace", slug="report-workspace")
    provision_user(
        db,
        organization_id=org["id"],
        email="report-owner@example.test",
        password="ReportOwner!12345",
        display_name="Report Owner",
        role="owner",
    )
    client = app.test_client()
    login = client.post(
        "/login",
        data={"email": "report-owner@example.test", "password": "ReportOwner!12345"},
    )
    assert login.status_code == 302

    import numpy as np
    import pandas as pd

    rows = 120
    rng = np.random.default_rng(23)
    frame = pd.DataFrame(
        {
            "age": rng.integers(20, 65, rows),
            "balance": rng.normal(1500, 500, rows),
            "channel": np.where(np.arange(rows) % 2, "online", "branch"),
            "subscribed": np.where(np.arange(rows) % 4 == 0, "yes", "no"),
        }
    )
    upload = client.post(
        "/datasets/upload",
        data={"file": (BytesIO(frame.to_csv(index=False).encode("utf-8")), "report.csv")},
        content_type="multipart/form-data",
    )
    assert upload.status_code == 302
    dataset_id = upload.headers["Location"].rstrip("/").split("/")[-1]

    report = client.get(f"/datasets/{dataset_id}/report.pdf")

    assert report.status_code == 200
    assert report.mimetype == "application/pdf"
    assert report.data.startswith(b"%PDF-")
    with db.transaction(org_id=org["id"]) as session:
        audit = session.fetchone(
            "SELECT action, resource_type, resource_id FROM audit_events "
            "WHERE organization_id = ? AND action = ? AND resource_id = ?",
            (org["id"], "dataset.export_intelligence_pdf", dataset_id),
        )
    assert audit is not None
    assert audit["resource_type"] == "dataset"
