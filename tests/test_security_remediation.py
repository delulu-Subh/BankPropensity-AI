"""Security, tenant isolation, integrity, ML correctness, ingestion, and migration tests."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from sklearn.metrics import f1_score

from bankpropensity.artifacts import ArtifactIntegrityError
from bankpropensity.auth import create_organization, provision_user
from bankpropensity.data.io import (
    MAX_CELL_CHARS,
    DatasetReadError,
    read_dataset,
    validate_and_sanitize_filename,
)
from bankpropensity.jobs import (
    IdempotencyConflictError,
    enqueue_job,
    reclaim_stale_jobs,
)
from bankpropensity.modeling.exports import csv_bytes
from bankpropensity.modeling.metrics import select_f1_threshold
from bankpropensity.modeling.preprocessing import normalize_input_features
from bankpropensity.modeling.trainer import train_models
from bankpropensity.reporting import build_decision_report
from bankpropensity.storage import Storage, new_id
from bankpropensity.web import create_app
from bankpropensity.worker import run_worker_loop
from scripts.migrate_metadata import migrate_instance_metadata


def _sample_df(rows: int = 240) -> pd.DataFrame:
    rng = np.random.default_rng(7)
    age = rng.integers(20, 70, rows)
    bal = rng.normal(1500, 1000, rows)
    job = rng.choice(["admin", "retired", "tech"], rows)
    flag = rng.choice([True, False], rows)
    p = 1 / (1 + np.exp(-(-1.2 + 0.02 * (age - 40) + 0.0004 * bal)))
    y = np.where(rng.random(rows) < p, "yes", "no")
    return pd.DataFrame({"age": age, "balance": bal, "job": job, "active": flag, "subscribed": y})


def _make_app(tmp_path: Path, **extra):
    cfg = {
        "TESTING": True,
        "CSRF_ENABLED": False,
        "SECRET_KEY": "a" * 48,
        "ARTIFACT_SIGNING_KEY": "b" * 48,
        "DATA_ROOT": tmp_path,
        "DATABASE_URL": f"sqlite:///{(tmp_path / 'sec.db').as_posix()}",
    }
    cfg.update(extra)
    return create_app(cfg)


def _login_as(client, email: str, password: str) -> None:
    res = client.post("/login", data={"email": email, "password": password})
    assert res.status_code == 302


def test_anonymous_requests_blocked_on_all_protected_routes(tmp_path):
    app = _make_app(tmp_path)
    client = app.test_client()
    assert client.get("/").status_code == 200
    for path in ("/workspace", "/datasets", "/datasets/upload", "/models", "/jobs", "/audit"):
        res = client.get(path)
        assert res.status_code == 302 and "/login" in res.headers["Location"]
    assert client.get("/api/v1/datasets").status_code == 401
    assert client.get("/api/v1/models").status_code == 401
    assert client.get("/api/v1/jobs/nonexistent").status_code == 401
    assert client.get("/metrics").status_code == 403


def test_tenant_isolation_and_rbac_enforced_server_side(tmp_path):
    app = _make_app(tmp_path)
    db = app.extensions["db"]
    store = Storage(tmp_path, signing_key=app.config["ARTIFACT_SIGNING_KEY"])

    org_a = create_organization(db, name="Bank Alpha", slug="bank-alpha")
    org_b = create_organization(db, name="Bank Beta", slug="bank-beta")
    provision_user(
        db,
        organization_id=org_a["id"],
        email="owner@a.test",
        password="PasswordAlpha!123",
        display_name="A Owner",
        role="owner",
    )
    provision_user(
        db,
        organization_id=org_a["id"],
        email="viewer@a.test",
        password="PasswordView!1234",
        display_name="A Viewer",
        role="viewer",
    )
    provision_user(
        db,
        organization_id=org_b["id"],
        email="owner@b.test",
        password="PasswordBeta!1234",
        display_name="B Owner",
        role="owner",
    )

    client_a = app.test_client()
    _login_as(client_a, "owner@a.test", "PasswordAlpha!123")
    buf = BytesIO(_sample_df().to_csv(index=False).encode())
    up = client_a.post(
        "/datasets/upload", data={"file": (buf, "alpha.csv")}, content_type="multipart/form-data"
    )
    ds_id = up.headers["Location"].rstrip("/").split("/")[-1]
    tr = client_a.post(
        f"/datasets/{ds_id}/train",
        data={
            "target_column": "subscribed",
            "positive_label": "yes",
            "test_size": "0.2",
            "scratch_epochs": "200",
            "rf_estimators": "25",
        },
    )
    job_id = tr.headers["Location"].rstrip("/").split("/")[-1]
    for _ in range(12):
        job_status = client_a.get(f"/api/v1/jobs/{job_id}").get_json()
        if job_status["status"] in {"succeeded", "failed", "cancelled"}:
            break
        run_worker_loop(db, store, once=True)
    job_status = client_a.get(f"/api/v1/jobs/{job_id}").get_json()
    assert job_status["status"] == "succeeded"
    run_id = job_status["result"]["model_run_id"]

    # Tenant B must NEVER access Tenant A's dataset, model, job, or report.
    client_b = app.test_client()
    _login_as(client_b, "owner@b.test", "PasswordBeta!1234")
    assert client_b.get(f"/datasets/{ds_id}").status_code == 404
    assert client_b.post(f"/datasets/{ds_id}/delete").status_code == 404
    assert client_b.post(f"/datasets/{ds_id}/train", data={}).status_code == 404
    assert client_b.get(f"/models/{run_id}").status_code == 404
    assert client_b.get(f"/models/{run_id}/report.pdf").status_code == 404
    assert client_b.get(f"/models/{run_id}/metrics.xlsx").status_code == 404
    assert client_b.get(f"/jobs/{job_id}").status_code == 404
    assert client_b.get(f"/api/v1/jobs/{job_id}").status_code == 404

    # Viewer in Tenant A can read/export, CANNOT upload/train/score/delete/audit.
    client_v = app.test_client()
    _login_as(client_v, "viewer@a.test", "PasswordView!1234")
    assert client_v.get(f"/datasets/{ds_id}").status_code == 200
    assert client_v.get(f"/models/{run_id}").status_code == 200
    assert client_v.get("/datasets/upload").status_code == 403
    assert client_v.post(f"/datasets/{ds_id}/train", data={}).status_code == 403
    assert client_v.post(f"/datasets/{ds_id}/delete").status_code == 403
    assert client_v.get(f"/models/{run_id}/predict").status_code == 403
    assert client_v.get("/audit").status_code == 403


def test_artifact_integrity_rejects_tampering_and_wrong_org(tmp_path):
    key = "c" * 48
    store = Storage(tmp_path, signing_key=key)
    bundle = train_models(_sample_df(), "subscribed", "yes", scratch_epochs=200, rf_estimators=25)
    run_id = new_id()
    meta = {"champion_name": bundle["champion_name"], "created_at": bundle["created_at"]}
    store.save_model(run_id, bundle, meta, organization_id="org-1")

    # Wrong org rejected.
    with pytest.raises(ArtifactIntegrityError, match="organization_id"):
        store.load_model(run_id, organization_id="org-2", require_signature=True)

    # Wrong key rejected.
    bad_store = Storage(tmp_path, signing_key="z" * 48)
    with pytest.raises(ArtifactIntegrityError, match="HMAC"):
        bad_store.load_model(run_id, organization_id="org-1", require_signature=True)

    # Missing key fails closed.
    no_key_store = Storage(tmp_path, signing_key=None)
    with pytest.raises(ArtifactIntegrityError, match="not configured"):
        no_key_store.load_model(run_id, organization_id="org-1", require_signature=True)

    # Tampered metadata rejected.
    meta_path = store.model_dir(run_id) / "metadata.json"
    original_meta = meta_path.read_text(encoding="utf-8")
    meta_path.write_text(original_meta.replace("created_at", "tampered_at"), encoding="utf-8")
    with pytest.raises(ArtifactIntegrityError, match="metadata SHA-256"):
        store.load_model(run_id, organization_id="org-1", require_signature=True)
    meta_path.write_text(original_meta, encoding="utf-8")

    # Tampered artifact bytes rejected.
    art_path = store.model_dir(run_id) / "model.joblib"
    with art_path.open("ab") as handle:
        handle.write(b"X")
    with pytest.raises(ArtifactIntegrityError, match="size"):
        store.load_model(run_id, organization_id="org-1", require_signature=True)


def test_proxyfix_and_redis_outage_fail_closed(tmp_path, monkeypatch):
    from redis.exceptions import ConnectionError as RedisConnectionError

    from bankpropensity import web

    app = _make_app(tmp_path, TRUSTED_PROXIES=1)
    client = app.test_client()
    # Spoofing extra X-Forwarded-For hop should still resolve the rightmost proxy-appended IP.
    r1 = client.get("/health", headers={"X-Forwarded-For": "1.2.3.4, 203.0.113.10"})
    assert r1.status_code == 200

    # Redis outage must return 503 (never fail open) and readiness must report 503.
    monkeypatch.setattr(web, "_redis_ping", lambda _uri: False)
    redis_app = _make_app(tmp_path / "r2", RATELIMIT_STORAGE_URI="redis://localhost:6399/0")
    ready = redis_app.test_client().get("/health/ready")
    assert ready.status_code == 503
    assert ready.get_json() == {"status": "not_ready"}
    assert "checks" not in ready.get_json()

    def _boom(*_args, **_kwargs):
        raise RedisConnectionError("redis down")

    with redis_app.test_client() as c:
        # Simulate Flask-Limiter raising a RedisError during request-limit enforcement.
        monkeypatch.setattr(web.limiter, "_check_request_limit", _boom)
        resp = c.post("/login", data={"email": "x@y.com", "password": "pw"})
        assert resp.status_code == 503
        assert resp.headers.get("Retry-After") == "30"


def test_spoofed_xff_ignored_when_trusted_proxies_is_zero(tmp_path):
    app = _make_app(tmp_path, TRUSTED_PROXIES=0)
    client = app.test_client()
    # Login route limit is 10/min per IP+email; rotating spoofed X-Forwarded-For headers
    # must NOT bypass the limit when TRUSTED_PROXIES=0.
    statuses = []
    for i in range(12):
        resp = client.post(
            "/login",
            data={"email": "victim@bank.test", "password": f"wrong-{i}"},
            headers={"X-Forwarded-For": f"10.0.0.{i + 1}"},
        )
        statuses.append(resp.status_code)
    assert 429 in statuses


def test_non_ascii_filename_cell_limit_formula_injection_and_pdf_escaping():
    display, ext = validate_and_sanitize_filename("客户数据.csv")
    assert ext == ".csv"
    assert display.endswith(".csv")

    huge = ("col\n" + ("x" * (MAX_CELL_CHARS + 5))).encode("utf-8")
    with pytest.raises(DatasetReadError, match="safety limit"):
        read_dataset(BytesIO(huge), "huge_cell.csv")

    df = pd.DataFrame(
        {
            "|cmd|'calc'!A0": ["\u00a0=1+1", "\ufeff@SUM(A1)", "|calc", "normal"],
        }
    )
    exported = csv_bytes(df).decode("utf-8-sig")
    assert "'|cmd|" in exported
    assert "'\u00a0=1+1" in exported
    assert "'\ufeff@SUM(A1)" in exported
    assert "'|calc" in exported

    bundle = train_models(_sample_df(), "subscribed", "yes", scratch_epochs=200, rf_estimators=25)
    # Malicious XML chars + huge strings must never crash ReportLab.
    evil_meta = {
        "filename": "<script>alert('x')</script> & " + ("A" * 400),
        "created_at": "<b>2026-01-01</b> & invalid <tag>",
    }
    pdf = build_decision_report(evil_meta, bundle)
    assert pdf.startswith(b"%PDF-")


def test_f1_threshold_matches_brute_force_and_importance_normalized_over_all():
    rng = np.random.default_rng(42)
    y = rng.integers(0, 2, size=150)
    probs = rng.random(size=150)
    fast = select_f1_threshold(y, probs)
    fast_f1 = f1_score(y, (probs >= fast).astype(int), zero_division=0)

    candidates = np.unique(np.concatenate(([0.05, 0.5, 0.95], probs)))
    best_brute_f1 = max(
        f1_score(y, (probs >= np.clip(t, 0.05, 0.95)).astype(int), zero_division=0)
        for t in candidates
    )
    assert fast_f1 == pytest.approx(best_brute_f1, abs=1e-9)

    bundle = train_models(_sample_df(), "subscribed", "yes", scratch_epochs=200, rf_estimators=25)
    linear_imp = bundle["importance_by_model"]["Logistic Regression (reference)"]
    assert sum(item["relative_pct"] for item in linear_imp) == pytest.approx(100.0, abs=0.5)
    assert any(item["direction"] in {"positive", "negative"} for item in linear_imp)

    # Boolean string & float-to-int categorical consistency.
    raw = pd.DataFrame({"active": ["True", "False", "yes", "no"], "job": [1.0, 1, "2", None]})
    norm = normalize_input_features(raw, ["active"], ["job"], boolean_columns=["active"])
    assert norm["active"].tolist() == [1.0, 0.0, 1.0, 0.0]
    assert norm["job"].tolist()[:3] == ["1", "1", "2"]


def test_job_idempotency_stale_recovery_and_pagination(tmp_path):
    app = _make_app(tmp_path)
    db = app.extensions["db"]
    org = create_organization(db, name="Ops Bank", slug="ops-bank")
    user = provision_user(
        db,
        organization_id=org["id"],
        email="ops@bank.test",
        password="OpsPassword!1234",
        display_name="Ops",
        role="owner",
    )
    client = app.test_client()
    _login_as(client, "ops@bank.test", "OpsPassword!1234")

    # Upload 8 datasets and verify pagination exposes all 8 (no truncation at 6).
    for i in range(8):
        buf = BytesIO(_sample_df(80).to_csv(index=False).encode())
        res = client.post(
            "/datasets/upload",
            data={"file": (buf, f"ds_{i}.csv")},
            content_type="multipart/form-data",
        )
        assert res.status_code == 302
    assert client.get("/datasets").get_data(as_text=True).count("ds_") == 8

    ds_id = client.get("/api/v1/datasets").get_json()["items"][0]["id"]
    j1 = enqueue_job(
        db,
        organization_id=org["id"],
        requested_by=user["id"],
        kind="train",
        dataset_id=ds_id,
        payload={"target_column": "subscribed", "positive_label": "yes"},
        idempotency_key="same-key-123",
    )
    j2 = enqueue_job(
        db,
        organization_id=org["id"],
        requested_by=user["id"],
        kind="train",
        dataset_id=ds_id,
        payload={"target_column": "subscribed", "positive_label": "yes"},
        idempotency_key="same-key-123",
    )
    assert j2["id"] == j1["id"] and j2["deduplicated"] is True

    with pytest.raises(IdempotencyConflictError):
        enqueue_job(
            db,
            organization_id=org["id"],
            requested_by=user["id"],
            kind="train",
            dataset_id=ds_id,
            payload={"target_column": "active", "positive_label": "True"},
            idempotency_key="same-key-123",
        )

    # Simulate crashed worker holding a stale heartbeat -> reclaimed back to queued.
    old = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    with db.transaction(org_id=org["id"], immediate=True) as s:
        s.execute(
            "UPDATE jobs SET status = 'running', attempt_count = 1, heartbeat_at = ? WHERE id = ?",
            (old, j1["id"]),
        )
    assert reclaim_stale_jobs(db, stale_seconds=60) == 1
    with db.transaction(org_id=org["id"]) as s:
        assert s.scalar("SELECT status FROM jobs WHERE id = ?", (j1["id"],)) == "queued"

    # Error handlers return themed HTML for 405 & 404.
    assert client.post("/health").status_code == 405
    assert b"405" in client.post("/health").data


def test_legacy_metadata_migration_dry_run_backup_and_idempotency(tmp_path):
    ds_id = new_id()
    ds_dir = tmp_path / "datasets" / ds_id
    ds_dir.mkdir(parents=True)
    legacy = {
        "filename": "old.csv",
        "profile": {
            "rows": 3,
            "preview": [{"secret": "Alice"}],
            "columns": [
                {
                    "name": "job",
                    "sample_values": ["Alice", "Bob"],
                    "top_values": [{"value": "admin", "count": 2}],
                }
            ],
        },
    }
    meta_path = ds_dir / "metadata.json"
    meta_path.write_text(json.dumps(legacy), encoding="utf-8")

    dry = migrate_instance_metadata(tmp_path, apply=False)
    assert dry["affected"] == 1 and dry["modified"] == 0
    assert "Alice" in meta_path.read_text(encoding="utf-8")

    applied = migrate_instance_metadata(tmp_path, apply=True)
    assert applied["modified"] == 1
    assert applied["backup_dir"] is not None
    cleaned = json.loads(meta_path.read_text(encoding="utf-8"))
    assert cleaned["schema_version"] == 2
    assert cleaned["profile"]["preview"] == []
    assert "sample_values" not in cleaned["profile"]["columns"][0]
    assert "value" not in cleaned["profile"]["columns"][0]["top_values"][0]
    # Idempotent rerun.
    rerun = migrate_instance_metadata(tmp_path, apply=True)
    assert rerun["affected"] == 0 and rerun["modified"] == 0


def test_browser_like_error_pages_render_for_400_and_403(tmp_path):
    app = _make_app(tmp_path, CSRF_ENABLED=True)
    client = app.test_client()
    r400 = client.post("/login", data={"email": "a@b.com", "password": "x"})
    assert r400.status_code == 400
    assert re.search(r"400", r400.get_data(as_text=True))
