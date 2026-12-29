"""Additional release-gate tests for high-risk BankPropensity AI flows."""

# isort: skip_file
from __future__ import annotations

import io
import json
import pathlib
import re

import pytest

from bankpropensity.auth import create_organization, provision_user
from bankpropensity.data.io import DatasetReadError, read_dataset
from bankpropensity.data.request_validation import parse_prediction_record
from bankpropensity.jobs import IdempotencyConflictError, enqueue_job
from bankpropensity.web import create_app


CSV = (
    b"age,segment,subscribed\n"
    b"24,retail,yes\n"
    b"28,small_business,no\n"
    b"31,retail,yes\n"
    b"35,small_business,no\n"
    b"42,retail,yes\n"
    b"48,small_business,no\n"
    b"53,retail,yes\n"
    b"61,small_business,no\n"
)
PASSWORD = "ReleaseGate!Password2026"


def make_app(tmp_path: pathlib.Path, *, csrf_enabled: bool = False):
    return create_app(
        {
            "TESTING": True,
            "ENVIRONMENT": "test",
            "CSRF_ENABLED": csrf_enabled,
            "SECRET_KEY": "release-gate-session-secret-value-0123456789",
            "ARTIFACT_SIGNING_KEY": "release-gate-artifact-signing-value-0123456789",
            "DATA_ROOT": tmp_path,
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'release-gate.sqlite3').as_posix()}",
        }
    )


def add_user(db, *, org_name: str, slug: str, email: str, role: str):
    organization = create_organization(db, name=org_name, slug=slug)
    user = provision_user(
        db,
        organization_id=organization["id"],
        email=email,
        password=PASSWORD,
        display_name=email.split("@")[0],
        role=role,
    )
    return organization, user


def login(client, email: str):
    response = client.post("/login", data={"email": email, "password": PASSWORD})
    assert response.status_code == 302


def upload_request_key_from_html(html: str) -> str:
    match = re.search(
        r'name="upload_request_key"\s+value="([a-f0-9]{32})"',
        html,
    )
    assert match, "Expected a 128-bit upload request token in the form."
    return match.group(1)


def upload_csv(
    client,
    filename: str = "release-gate.csv",
    *,
    upload_request_key: str | None = None,
) -> str:
    if upload_request_key is None:
        form_html = client.get("/datasets/upload").get_data(as_text=True)
        upload_request_key = upload_request_key_from_html(form_html)
    response = client.post(
        "/datasets/upload",
        data={
            "upload_request_key": upload_request_key,
            "file": (io.BytesIO(CSV), filename),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 302
    return response.headers["Location"].rstrip("/").split("/")[-1]


def test_cross_tenant_dataset_idor_is_not_found_for_read_mutate_and_report(tmp_path):
    app = make_app(tmp_path)
    db = app.extensions["db"]
    org_a, _ = add_user(
        db,
        org_name="Release Gate Tenant A",
        slug="release-gate-tenant-a",
        email="owner-a@release-gate.test",
        role="owner",
    )
    add_user(
        db,
        org_name="Release Gate Tenant B",
        slug="release-gate-tenant-b",
        email="owner-b@release-gate.test",
        role="owner",
    )
    client_a = app.test_client()
    login(client_a, "owner-a@release-gate.test")
    dataset_id = upload_csv(client_a)
    assert client_a.get(f"/datasets/{dataset_id}").status_code == 200

    client_b = app.test_client()
    login(client_b, "owner-b@release-gate.test")
    assert client_b.get(f"/datasets/{dataset_id}").status_code == 404
    assert client_b.get(f"/datasets/{dataset_id}/report.pdf").status_code == 404
    assert client_b.post(f"/datasets/{dataset_id}/delete").status_code == 404
    assert client_b.post(f"/datasets/{dataset_id}/train", data={}).status_code == 404

    with db.transaction(org_id=org_a["id"]) as session:
        row = session.fetchone(
            "SELECT id, deleted_at FROM datasets WHERE organization_id = ? AND id = ?",
            (org_a["id"], dataset_id),
        )
    assert row is not None and row["deleted_at"] is None


def test_viewer_cannot_upload_train_or_delete_even_with_known_dataset_id(tmp_path):
    app = make_app(tmp_path)
    db = app.extensions["db"]
    organization = create_organization(db, name="RBAC Gate Org", slug="rbac-gate-org")
    provision_user(
        db,
        organization_id=organization["id"],
        email="owner@rbac-gate.test",
        password=PASSWORD,
        display_name="Owner",
        role="owner",
    )
    provision_user(
        db,
        organization_id=organization["id"],
        email="viewer@rbac-gate.test",
        password=PASSWORD,
        display_name="Viewer",
        role="viewer",
    )
    owner = app.test_client()
    login(owner, "owner@rbac-gate.test")
    dataset_id = upload_csv(owner)

    viewer = app.test_client()
    login(viewer, "viewer@rbac-gate.test")
    assert viewer.get(f"/datasets/{dataset_id}").status_code == 200
    assert viewer.get("/datasets/upload").status_code == 403
    assert viewer.post(
        f"/datasets/{dataset_id}/train",
        data={"target_column": "subscribed", "positive_label": "yes"},
    ).status_code == 403
    assert viewer.post(f"/datasets/{dataset_id}/unsupervised", data={}).status_code == 403
    assert viewer.post(f"/datasets/{dataset_id}/delete").status_code == 403
    assert viewer.get("/audit").status_code == 403


def _csrf_from_html(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    if not match:
        match = re.search(r'value="([^"]+)"\s+name="csrf_token"', html)
    assert match, "Expected a CSRF token in the rendered form."
    return match.group(1)


def test_csrf_is_required_for_login_and_mutations_and_rotates_after_login(tmp_path):
    app = make_app(tmp_path, csrf_enabled=True)
    db = app.extensions["db"]
    add_user(
        db,
        org_name="CSRF Gate Org",
        slug="csrf-gate-org",
        email="csrf@release-gate.test",
        role="owner",
    )
    client = app.test_client()
    pre_auth_token = _csrf_from_html(client.get("/login").get_data(as_text=True))

    denied_login = client.post(
        "/login",
        data={"email": "csrf@release-gate.test", "password": PASSWORD},
    )
    assert denied_login.status_code == 400
    accepted_login = client.post(
        "/login",
        data={
            "email": "csrf@release-gate.test",
            "password": PASSWORD,
            "csrf_token": pre_auth_token,
        },
    )
    assert accepted_login.status_code == 302

    upload_form_html = client.get("/datasets/upload").get_data(as_text=True)
    post_auth_token = _csrf_from_html(upload_form_html)
    upload_request_key = upload_request_key_from_html(upload_form_html)
    assert post_auth_token != pre_auth_token
    denied_upload = client.post(
        "/datasets/upload",
        data={"file": (io.BytesIO(CSV), "missing-csrf.csv")},
        content_type="multipart/form-data",
    )
    assert denied_upload.status_code == 400
    accepted_upload = client.post(
        "/datasets/upload",
        data={
            "csrf_token": post_auth_token,
            "upload_request_key": upload_request_key,
            "file": (io.BytesIO(CSV), "valid-csrf.csv"),
        },
        content_type="multipart/form-data",
    )
    assert accepted_upload.status_code == 302


def test_csv_parser_rejects_ragged_duplicate_empty_and_oversized_cells():
    with pytest.raises(DatasetReadError):
        read_dataset(io.BytesIO(b"age,segment\n24,retail,extra\n"), "ragged.csv")
    with pytest.raises(DatasetReadError):
        read_dataset(io.BytesIO(b"age, age \n24,retail\n"), "duplicate-header.csv")
    with pytest.raises(DatasetReadError):
        read_dataset(io.BytesIO(b",segment\n24,retail\n"), "empty-header.csv")
    with pytest.raises(DatasetReadError):
        read_dataset(
            io.BytesIO(("comment\n" + ("x" * 4_097) + "\n").encode("utf-8")),
            "oversized-cell.csv",
        )


def test_idempotency_and_prediction_contract_reject_replay_conflict_and_malicious_json(tmp_path):
    app = make_app(tmp_path)
    db = app.extensions["db"]
    organization, user = add_user(
        db,
        org_name="Idempotency Gate Org",
        slug="idempotency-gate-org",
        email="jobs@release-gate.test",
        role="owner",
    )
    client = app.test_client()
    login(client, "jobs@release-gate.test")
    dataset_id = upload_csv(client)

    first = enqueue_job(
        db,
        organization_id=organization["id"],
        requested_by=user["id"],
        kind="train",
        dataset_id=dataset_id,
        payload={"target_column": "subscribed", "positive_label": "yes"},
        idempotency_key="qa-release-gate-key-001",
    )
    replay = enqueue_job(
        db,
        organization_id=organization["id"],
        requested_by=user["id"],
        kind="train",
        dataset_id=dataset_id,
        payload={"target_column": "subscribed", "positive_label": "yes"},
        idempotency_key="qa-release-gate-key-001",
    )
    assert replay["id"] == first["id"]
    assert replay["deduplicated"] is True

    with pytest.raises(IdempotencyConflictError):
        enqueue_job(
            db,
            organization_id=organization["id"],
            requested_by=user["id"],
            kind="train",
            dataset_id=dataset_id,
            payload={"target_column": "balance", "positive_label": "yes"},
            idempotency_key="qa-release-gate-key-001",
        )

    bundle = {
        "input_columns": ["age", "active", "city"],
        "numeric_columns": ["age"],
        "boolean_columns": ["active"],
        "date_columns": [],
    }
    valid = parse_prediction_record(
        json.dumps({"age": 27, "active": True, "city": "Kolkata"}), bundle
    )
    assert valid == {"age": 27, "active": True, "city": "Kolkata"}
    malformed = (
        '{"age": 24, "age": 25}',
        '{"age": NaN}',
        '{"age": 24, "unknown_feature": 1}',
        '{"age": "twenty-four"}',
        json.dumps({"age": 24, "city": "x" * 65_000}),
    )
    for payload in malformed:
        with pytest.raises(ValueError):
            parse_prediction_record(payload, bundle)
    deeply_nested = '{"city":' + ("[" * 26) + '"x"' + ("]" * 26) + "}"
    with pytest.raises(ValueError):
        parse_prediction_record(deeply_nested, bundle)


def test_api_error_envelopes_and_v1_openapi_contract_are_consistent(tmp_path):
    app = make_app(tmp_path)
    anonymous = app.test_client()

    unauthenticated = anonymous.get("/api/v1/datasets")
    assert unauthenticated.status_code == 401
    payloads = [unauthenticated.get_json()]

    _organization, _user = add_user(
        app.extensions["db"],
        org_name="API Contract Org",
        slug="api-contract-org",
        email="api-contract@release-gate.test",
        role="owner",
    )
    client = app.test_client()
    login(client, "api-contract@release-gate.test")
    missing = client.get("/api/v1/jobs/nonexistent-job-id")
    wrong_method = client.post("/api/v1/datasets")
    assert missing.status_code == 404
    assert wrong_method.status_code == 405
    payloads.extend([missing.get_json(), wrong_method.get_json()])

    for response, payload in zip(
        [unauthenticated, missing, wrong_method], payloads, strict=True
    ):
        assert set(payload) == {"error", "code", "request_id"}
        assert payload["code"] == response.status_code
        assert payload["error"]
        assert payload["request_id"] == response.headers["X-Request-ID"]

    spec_path = pathlib.Path(__file__).resolve().parents[1] / "docs" / "openapi-v1.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    assert spec["openapi"].startswith("3.1.")
    assert {
        "/api/v1/jobs/{job_id}",
        "/api/v1/datasets",
        "/api/v1/models",
    }.issubset(spec["paths"])
    error_schema = spec["components"]["schemas"]["ApiError"]
    assert set(error_schema["required"]) == {"error", "code", "request_id"}
    for path in spec["paths"].values():
        for operation in path.values():
            for response_code in ("401", "405", "429"):
                assert response_code in operation["responses"]


def test_job_failure_messages_do_not_leak_internal_filesystem_paths():
    from bankpropensity.data.io import DatasetReadError
    from bankpropensity.jobs import _safe_job_error_message

    secret_path = "/srv/bankpropensity/private/tenant-dataset.csv"
    internal_error = _safe_job_error_message(FileNotFoundError(secret_path))
    assert secret_path not in internal_error
    assert internal_error == "Job could not be completed due to an internal error."

    validation_error = _safe_job_error_message(
        DatasetReadError("The dataset contains duplicate column names.")
    )
    assert validation_error == "The dataset contains duplicate column names."
    assert len(validation_error) <= 400



def test_user_membership_and_audit_event_roll_back_as_one_transaction(tmp_path):
    import sqlite3

    app = make_app(tmp_path)
    db = app.extensions["db"]
    organization = create_organization(
        db,
        name="Audit Rollback Org",
        slug="audit-rollback-org",
    )
    with db.transaction(immediate=True) as session:
        session.execute("DROP TABLE audit_events")

    with pytest.raises(sqlite3.OperationalError):
        provision_user(
            db,
            organization_id=organization["id"],
            email="rollback@release-gate.test",
            password=PASSWORD,
            display_name="Rollback User",
            role="analyst",
        )

    with db.transaction(org_id=organization["id"]) as session:
        user = session.fetchone(
            "SELECT id FROM users WHERE email = ?",
            ("rollback@release-gate.test",),
        )
        membership = session.fetchone(
            "SELECT user_id FROM memberships WHERE organization_id = ?",
            (organization["id"],),
        )
    assert user is None
    assert membership is None


def test_postgres_pool_exhaustion_maps_to_retryable_database_unavailable(tmp_path):
    from contextlib import contextmanager

    from bankpropensity import db as db_module

    class PoolTimeout(Exception):
        __module__ = "psycopg_pool.pool"

    class ExhaustedPool:
        @contextmanager
        def connection(self, timeout):
            assert timeout == 5.0
            raise PoolTimeout("pool is full")
            yield None

    database = db_module.Database(f"sqlite:///{(tmp_path / 'pool.sqlite3').as_posix()}")
    database.backend = "postgres"
    database._postgres_pool = ExhaustedPool()
    try:
        with pytest.raises(
            db_module.DatabaseUnavailableError,
            match="database is temporarily unavailable",
        ):
            with database.transaction():
                pytest.fail("Pool exhaustion must fail before a session is yielded.")
    finally:
        database._postgres_pool = None
        database.close()


def test_postgres_pool_size_limits_are_hard_capped_at_64():
    from bankpropensity.db import _bounded_pool_sizes

    assert _bounded_pool_sizes(100, 200) == (64, 64)
    assert _bounded_pool_sizes(-10, 0) == (1, 1)
    assert _bounded_pool_sizes(5, 3) == (5, 5)



def test_database_pool_outage_returns_retryable_api_503(tmp_path, monkeypatch):
    from bankpropensity import web
    from bankpropensity.db import DatabaseUnavailableError

    app = make_app(tmp_path)
    add_user(
        app.extensions["db"],
        org_name="Database Outage Org",
        slug="database-outage-org",
        email="database-outage@release-gate.test",
        role="owner",
    )
    client = app.test_client()
    login(client, "database-outage@release-gate.test")

    def fail_database(*_args, **_kwargs):
        raise DatabaseUnavailableError("private database host detail")

    monkeypatch.setattr(web, "get_job", fail_database)
    response = client.get("/api/v1/jobs/outage-test")
    assert response.status_code == 503
    assert int(response.headers["Retry-After"]) > 0
    payload = response.get_json()
    assert payload["code"] == 503
    assert payload["request_id"] == response.headers["X-Request-ID"]
    assert "private database host detail" not in response.get_data(as_text=True)


def test_dataset_upload_replay_is_idempotent_and_payload_conflict_is_rejected(tmp_path):
    app = make_app(tmp_path)
    db = app.extensions["db"]
    organization, user = add_user(
        db,
        org_name="Upload Idempotency Org",
        slug="upload-idempotency-org",
        email="upload-idempotency@release-gate.test",
        role="owner",
    )
    client = app.test_client()
    login(client, "upload-idempotency@release-gate.test")
    upload_request_key = upload_request_key_from_html(
        client.get("/datasets/upload").get_data(as_text=True)
    )

    first = client.post(
        "/datasets/upload",
        data={
            "upload_request_key": upload_request_key,
            "file": (io.BytesIO(CSV), "same-upload.csv"),
        },
        content_type="multipart/form-data",
    )
    replay = client.post(
        "/datasets/upload",
        data={
            "upload_request_key": upload_request_key,
            "file": (io.BytesIO(CSV), "same-upload.csv"),
        },
        content_type="multipart/form-data",
    )
    assert first.status_code == replay.status_code == 302
    assert first.headers["Location"] == replay.headers["Location"]

    with db.transaction(
        org_id=organization["id"], user_id=user["id"]
    ) as session:
        dataset_count = session.scalar(
            "SELECT COUNT(*) FROM datasets "
            "WHERE organization_id = ? AND created_by = ?",
            (organization["id"], user["id"]),
        )
        upload_audit_count = session.scalar(
            "SELECT COUNT(*) FROM audit_events "
            "WHERE organization_id = ? AND actor_user_id = ? AND action = 'dataset.uploaded'",
            (organization["id"], user["id"]),
        )
        jobs_before_conflict = session.scalar(
            "SELECT COUNT(*) FROM jobs WHERE organization_id = ?",
            (organization["id"],),
        )

    assert dataset_count == 1
    assert upload_audit_count == 1

    changed_csv = CSV.replace(b"24,retail,yes", b"25,retail,yes")
    conflict = client.post(
        "/datasets/upload",
        data={
            "upload_request_key": upload_request_key,
            "file": (io.BytesIO(changed_csv), "same-upload.csv"),
        },
        content_type="multipart/form-data",
    )
    assert conflict.status_code == 409

    with db.transaction(
        org_id=organization["id"], user_id=user["id"]
    ) as session:
        assert session.scalar(
            "SELECT COUNT(*) FROM datasets "
            "WHERE organization_id = ? AND created_by = ?",
            (organization["id"], user["id"]),
        ) == 1
        assert session.scalar(
            "SELECT COUNT(*) FROM audit_events "
            "WHERE organization_id = ? AND actor_user_id = ? AND action = 'dataset.uploaded'",
            (organization["id"], user["id"]),
        ) == 1
        assert session.scalar(
            "SELECT COUNT(*) FROM jobs WHERE organization_id = ?",
            (organization["id"],),
        ) == jobs_before_conflict


def test_dataset_upload_reconciles_when_commit_acknowledgement_is_lost(
    tmp_path, monkeypatch
):
    from contextlib import contextmanager

    from bankpropensity import web

    app = make_app(tmp_path)
    db = app.extensions["db"]
    organization, user = add_user(
        db,
        org_name="Upload Commit Recovery Org",
        slug="upload-commit-recovery-org",
        email="upload-commit-recovery@release-gate.test",
        role="owner",
    )
    client = app.test_client()
    login(client, "upload-commit-recovery@release-gate.test")
    upload_request_key = upload_request_key_from_html(
        client.get("/datasets/upload").get_data(as_text=True)
    )

    original_transaction = db.transaction
    transaction_calls = 0
    lost_acknowledgements = 0

    def transaction_with_lost_commit_ack(*, org_id=None, user_id=None, immediate=False):
        nonlocal transaction_calls, lost_acknowledgements
        transaction_calls += 1
        call_number = transaction_calls

        @contextmanager
        def transaction_context():
            nonlocal lost_acknowledgements
            with original_transaction(
                org_id=org_id,
                user_id=user_id,
                immediate=immediate,
            ) as session:
                yield session
            if call_number == 3:
                # Authentication and the idempotency lookup are the first two
                # transactions; the INSERT and audit row are committed in the third.
                # application losing the transaction acknowledgement after COMMIT.
                lost_acknowledgements += 1
                raise RuntimeError("simulated post-commit acknowledgement loss")

        return transaction_context()

    def no_automatic_jobs(_dataset_id, _frame, _profile):
        return {
            "version": 1,
            "state": "profiled",
            "profile_analysis": "completed",
            "jobs": [],
            "pending_decisions": [],
            "not_applicable": [],
            "errors": [],
        }

    monkeypatch.setattr(db, "transaction", transaction_with_lost_commit_ack)
    monkeypatch.setattr(web, "_queue_automatic_dataset_analyses", no_automatic_jobs)

    response = client.post(
        "/datasets/upload",
        data={
            "upload_request_key": upload_request_key,
            "file": (io.BytesIO(CSV), "commit-ack-loss.csv"),
        },
        content_type="multipart/form-data",
    )

    assert lost_acknowledgements == 1
    assert response.status_code == 302
    dataset_id = response.headers["Location"].rstrip("/").split("/")[-1]
    with original_transaction(
        org_id=organization["id"], user_id=user["id"]
    ) as session:
        assert session.scalar(
            "SELECT COUNT(*) FROM datasets "
            "WHERE organization_id = ? AND created_by = ?",
            (organization["id"], user["id"]),
        ) == 1
        committed = session.fetchone(
            "SELECT id, upload_request_key FROM datasets "
            "WHERE organization_id = ? AND created_by = ?",
            (organization["id"], user["id"]),
        )
        assert committed["id"] == dataset_id
        assert committed["upload_request_key"] == upload_request_key
        assert session.scalar(
            "SELECT COUNT(*) FROM audit_events "
            "WHERE organization_id = ? AND actor_user_id = ? "
            "AND action = 'dataset.uploaded'",
            (organization["id"], user["id"]),
        ) == 1


def test_concurrent_dataset_upload_retries_create_one_dataset(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from bankpropensity import web

    app = make_app(tmp_path)
    db = app.extensions["db"]
    organization, user = add_user(
        db,
        org_name="Concurrent Upload Org",
        slug="concurrent-upload-org",
        email="concurrent-upload@release-gate.test",
        role="owner",
    )
    token_client = app.test_client()
    login(token_client, "concurrent-upload@release-gate.test")
    upload_request_key = upload_request_key_from_html(
        token_client.get("/datasets/upload").get_data(as_text=True)
    )

    session_cookie = token_client.get_cookie(app.config["SESSION_COOKIE_NAME"])
    assert session_cookie is not None
    session_cookie_value = session_cookie.value
    barrier = Barrier(2)
    original_profile = web.profile_dataset

    def synchronized_profile(frame):
        barrier.wait(timeout=15)
        return original_profile(frame)

    monkeypatch.setattr(web, "profile_dataset", synchronized_profile)

    def submit_same_upload():
        client = app.test_client()
        client.set_cookie(app.config["SESSION_COOKIE_NAME"], session_cookie_value)
        return client.post(
            "/datasets/upload",
            data={
                "upload_request_key": upload_request_key,
                "file": (io.BytesIO(CSV), "concurrent-upload.csv"),
            },
            content_type="multipart/form-data",
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _index: submit_same_upload(), range(2)))

    assert [response.status_code for response in responses] == [302, 302]
    assert responses[0].headers["Location"] == responses[1].headers["Location"]
    with db.transaction(
        org_id=organization["id"], user_id=user["id"]
    ) as session:
        assert session.scalar(
            "SELECT COUNT(*) FROM datasets "
            "WHERE organization_id = ? AND created_by = ?",
            (organization["id"], user["id"]),
        ) == 1
        assert session.scalar(
            "SELECT COUNT(*) FROM audit_events "
            "WHERE organization_id = ? AND actor_user_id = ? AND action = 'dataset.uploaded'",
            (organization["id"], user["id"]),
        ) == 1


def test_dataset_upload_audit_failure_rolls_back_row_and_removes_staged_artifact(
    tmp_path, monkeypatch
):
    from bankpropensity import web

    app = make_app(tmp_path)
    db = app.extensions["db"]
    organization, user = add_user(
        db,
        org_name="Upload Rollback Org",
        slug="upload-rollback-org",
        email="upload-rollback@release-gate.test",
        role="owner",
    )
    client = app.test_client()
    login(client, "upload-rollback@release-gate.test")
    upload_request_key = upload_request_key_from_html(
        client.get("/datasets/upload").get_data(as_text=True)
    )

    def fail_upload_audit(*_args, **_kwargs):
        raise RuntimeError("simulated dataset upload audit failure")

    monkeypatch.setattr(web, "record_audit_event", fail_upload_audit)

    with pytest.raises(RuntimeError, match="simulated dataset upload audit failure"):
        client.post(
            "/datasets/upload",
            data={
                "upload_request_key": upload_request_key,
                "file": (io.BytesIO(CSV), "rollback-upload.csv"),
            },
            content_type="multipart/form-data",
        )

    with db.transaction(
        org_id=organization["id"], user_id=user["id"]
    ) as session:
        assert session.scalar(
            "SELECT COUNT(*) FROM datasets WHERE organization_id = ?",
            (organization["id"],),
        ) == 0
        assert session.scalar(
            "SELECT COUNT(*) FROM audit_events "
            "WHERE organization_id = ? AND action = 'dataset.uploaded'",
            (organization["id"],),
        ) == 0

    dataset_directory = tmp_path / "datasets"
    assert dataset_directory.is_dir()
    assert list(dataset_directory.iterdir()) == []


def test_dataset_upload_replay_resumes_interrupted_automatic_analysis(tmp_path, monkeypatch):
    from bankpropensity import web

    app = make_app(tmp_path)
    db = app.extensions["db"]
    organization, user = add_user(
        db,
        org_name="Upload Resume Org",
        slug="upload-resume-org",
        email="upload-resume@release-gate.test",
        role="owner",
    )
    client = app.test_client()
    login(client, "upload-resume@release-gate.test")
    upload_request_key = upload_request_key_from_html(
        client.get("/datasets/upload").get_data(as_text=True)
    )
    calls = []

    def interrupted_then_resumed(dataset_id, frame, profile):
        calls.append((dataset_id, len(frame), bool(profile)))
        if len(calls) == 1:
            raise RuntimeError("simulated process interruption after dataset commit")
        return {
            "version": 1,
            "state": "profiled",
            "profile_analysis": "completed",
            "jobs": [],
            "pending_decisions": [],
            "not_applicable": [],
            "errors": [],
        }

    monkeypatch.setattr(
        web,
        "_queue_automatic_dataset_analyses",
        interrupted_then_resumed,
    )
    payload = {
        "upload_request_key": upload_request_key,
        "file": (io.BytesIO(CSV), "resume-analysis.csv"),
    }

    with pytest.raises(RuntimeError, match="simulated process interruption"):
        client.post(
            "/datasets/upload",
            data=payload,
            content_type="multipart/form-data",
        )

    with db.transaction(
        org_id=organization["id"], user_id=user["id"]
    ) as session:
        committed = session.fetchone(
            "SELECT id, metadata FROM datasets "
            "WHERE organization_id = ? AND created_by = ? AND upload_request_key = ?",
            (organization["id"], user["id"], upload_request_key),
        )
        assert committed is not None
        assert session.scalar(
            "SELECT COUNT(*) FROM audit_events "
            "WHERE organization_id = ? AND actor_user_id = ? AND action = 'dataset.uploaded'",
            (organization["id"], user["id"]),
        ) == 1

    saved_metadata = json.loads(committed["metadata"])
    assert "auto_analysis" not in saved_metadata

    replay = client.post(
        "/datasets/upload",
        data={
            "upload_request_key": upload_request_key,
            "file": (io.BytesIO(CSV), "resume-analysis.csv"),
        },
        content_type="multipart/form-data",
    )
    assert replay.status_code == 302
    assert replay.headers["Location"].rstrip("/").endswith(str(committed["id"]))
    assert len(calls) == 2
    assert calls[0][0] == calls[1][0] == str(committed["id"])
    assert calls[0][1] == calls[1][1] > 0
    assert calls[0][2] is True
    assert calls[1][2] is True

    with db.transaction(
        org_id=organization["id"], user_id=user["id"]
    ) as session:
        rows = session.fetchall(
            "SELECT id, metadata FROM datasets "
            "WHERE organization_id = ? AND created_by = ?",
            (organization["id"], user["id"]),
        )
        assert len(rows) == 1
        assert json.loads(rows[0]["metadata"])["auto_analysis"]["state"] == "profiled"
        assert session.scalar(
            "SELECT COUNT(*) FROM audit_events "
            "WHERE organization_id = ? AND actor_user_id = ? AND action = 'dataset.uploaded'",
            (organization["id"], user["id"]),
        ) == 1


def test_job_idempotency_retention_is_bounded_and_supports_recovery_keys(tmp_path):
    from datetime import datetime, timedelta, timezone

    app = make_app(tmp_path)
    db = app.extensions["db"]
    organization, user = add_user(
        db,
        org_name="Long Idempotency Org",
        slug="long-idempotency-org",
        email="long-idempotency@release-gate.test",
        role="owner",
    )
    client = app.test_client()
    login(client, "long-idempotency@release-gate.test")
    dataset_id = upload_csv(client)
    job = enqueue_job(
        db,
        organization_id=organization["id"],
        requested_by=user["id"],
        kind="unsupervised_analysis",
        dataset_id=dataset_id,
        payload={"analysis": "profile"},
        idempotency_key="durable-auto-analysis-key",
        idempotency_ttl_hours=24 * 365 * 10,
    )
    assert job["id"]

    with db.transaction(
        org_id=organization["id"], user_id=user["id"]
    ) as session:
        key = session.fetchone(
            "SELECT expires_at FROM idempotency_keys "
            "WHERE organization_id = ? AND user_id = ? AND idempotency_key = ?",
            (organization["id"], user["id"], "durable-auto-analysis-key"),
        )
    expiry = datetime.fromisoformat(str(key["expires_at"]).replace("Z", "+00:00"))
    assert expiry > datetime.now(timezone.utc) + timedelta(days=365 * 9)

    with pytest.raises(ValueError, match="between 1 hour and 10 years"):
        enqueue_job(
            db,
            organization_id=organization["id"],
            requested_by=user["id"],
            kind="unsupervised_analysis",
            dataset_id=dataset_id,
            payload={"analysis": "invalid-ttl"},
            idempotency_key="invalid-retention-key",
            idempotency_ttl_hours=0,
        )


def test_upload_recovery_503_preserves_original_request_token(tmp_path, monkeypatch):
    from bankpropensity import web

    app = make_app(tmp_path)
    db = app.extensions["db"]
    organization, user = add_user(
        db,
        org_name="Upload Token Recovery Org",
        slug="upload-token-recovery-org",
        email="upload-token-recovery@release-gate.test",
        role="owner",
    )
    client = app.test_client()
    login(client, "upload-token-recovery@release-gate.test")
    upload_request_key = upload_request_key_from_html(
        client.get("/datasets/upload").get_data(as_text=True)
    )

    created = client.post(
        "/datasets/upload",
        data={
            "upload_request_key": upload_request_key,
            "file": (io.BytesIO(CSV), "recover-token.csv"),
        },
        content_type="multipart/form-data",
    )
    assert created.status_code == 302

    with db.transaction(
        org_id=organization["id"], user_id=user["id"]
    ) as session:
        row = session.fetchone(
            "SELECT id, metadata FROM datasets "
            "WHERE organization_id = ? AND created_by = ? AND upload_request_key = ?",
            (organization["id"], user["id"], upload_request_key),
        )
        metadata = json.loads(row["metadata"])
        metadata["auto_analysis"] = {"errors": ["simulated transient queue failure"]}
        session.execute(
            "UPDATE datasets SET metadata = ? WHERE organization_id = ? AND id = ?",
            (json.dumps(metadata), organization["id"], row["id"]),
        )

    original_queue = web._queue_automatic_dataset_analyses

    def fail_recovery(*_args, **_kwargs):
        raise RuntimeError("simulated temporary recovery outage")

    monkeypatch.setattr(web, "_queue_automatic_dataset_analyses", fail_recovery)
    failed = client.post(
        "/datasets/upload",
        data={
            "upload_request_key": upload_request_key,
            "file": (io.BytesIO(CSV), "recover-token.csv"),
        },
        content_type="multipart/form-data",
    )
    assert failed.status_code == 503
    returned_html = failed.get_data(as_text=True)
    returned_token = upload_request_key_from_html(returned_html)
    assert returned_token == upload_request_key

    monkeypatch.setattr(web, "_queue_automatic_dataset_analyses", original_queue)
    recovered = client.post(
        "/datasets/upload",
        data={
            "upload_request_key": returned_token,
            "file": (io.BytesIO(CSV), "recover-token.csv"),
        },
        content_type="multipart/form-data",
    )
    assert recovered.status_code == 302
    assert recovered.headers["Location"] == created.headers["Location"]

    with db.transaction(
        org_id=organization["id"], user_id=user["id"]
    ) as session:
        assert session.scalar(
            "SELECT COUNT(*) FROM datasets "
            "WHERE organization_id = ? AND created_by = ?",
            (organization["id"], user["id"]),
        ) == 1
        assert session.scalar(
            "SELECT COUNT(*) FROM audit_events "
            "WHERE organization_id = ? AND actor_user_id = ? AND action = 'dataset.uploaded'",
            (organization["id"], user["id"]),
        ) == 1
