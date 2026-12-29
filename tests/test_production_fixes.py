import csv
import hashlib
import json
from io import BytesIO

import pandas as pd
import pytest

from bankpropensity.data.io import DatasetReadError, read_dataset
from bankpropensity.data.profiling import profile_dataset
from bankpropensity.modeling.exports import csv_bytes
from bankpropensity.storage import Storage


def test_xlsx_reader_loads_a_bounded_workbook():
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.append([" age ", "outcome"])
    sheet.append([25, "yes"])
    sheet.append([30, "no"])
    payload = BytesIO()
    workbook.save(payload)
    payload.seek(0)

    frame = read_dataset(payload, "customers.xlsx")
    assert list(frame.columns) == ["age", "outcome"]
    assert frame["age"].tolist() == [25, 30]


def test_csv_row_limit_is_enforced_while_reading():
    data = ("value\n" + "\n".join(str(i) for i in range(50_001))).encode()
    with pytest.raises(DatasetReadError, match="50,000-row"):
        read_dataset(BytesIO(data), "oversized.csv")


def test_profile_does_not_persist_raw_values_or_row_previews():
    frame = pd.DataFrame(
        {
            "customer_name": ["Alice Example", "Bob Example", "Alice Example"],
            "segment": ["priority", "standard", "priority"],
            "balance": [100, 200, 300],
        }
    )
    profile = profile_dataset(frame)
    serialized = json.dumps(profile)
    assert profile["preview"] == []
    assert "sample_values" not in serialized
    assert "Alice Example" not in serialized
    assert "Bob Example" not in serialized
    assert "priority" not in serialized
    assert "standard" not in serialized


def test_csv_export_sanitizes_headers_and_text_values():
    frame = pd.DataFrame(
        {
            '=HYPERLINK("https://evil.example","click")': ["normal", "=1+1"],
            "safe": ["  @SUM(A1:A2)", "ordinary"],
        }
    )
    raw = csv_bytes(frame).decode("utf-8-sig")
    rows = list(csv.reader(raw.splitlines()))
    assert rows[0][0].startswith("'=")
    assert rows[1][0] == "normal"
    assert rows[2][0] == "'=1+1"
    assert rows[1][1].startswith("'  @")


def test_dataset_write_failure_removes_partial_resource(tmp_path):
    store = Storage(tmp_path)
    frame = pd.DataFrame({"x": [1, 2]})
    # A non-JSON-serializable object forces metadata publication to fail.
    with pytest.raises(TypeError):
        store.save_dataset(frame, {"bad": object()})
    assert not list(store.datasets.iterdir())


def test_atomic_json_failure_does_not_leave_temporary_files(tmp_path):
    destination = tmp_path / "metadata.json"
    with pytest.raises(TypeError):
        Storage.atomic_json(destination, {"bad": object()})
    assert not destination.exists()
    assert not list(tmp_path.glob(".json-*.tmp"))


def test_production_app_rejects_missing_secret_and_insecure_cookie(monkeypatch):
    pytest.importorskip("flask")
    from bankpropensity.web import create_app

    monkeypatch.delenv("BANKPROPENSITY_SECRET_KEY", raising=False)
    monkeypatch.delenv("BANKPROPENSITY_ARTIFACT_SIGNING_KEY", raising=False)
    monkeypatch.setenv("BANKPROPENSITY_ENV", "production")
    monkeypatch.setenv("BANKPROPENSITY_COOKIE_SECURE", "0")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app({"TESTING": True})

    with pytest.raises(RuntimeError, match="COOKIE_SECURE"):
        create_app(
            {
                "TESTING": True,
                "ENVIRONMENT": "production",
                "SECRET_KEY": "x" * 48,
                "ARTIFACT_SIGNING_KEY": "s" * 48,
                "SESSION_COOKIE_SECURE": False,
                "DATABASE_URL": "postgresql://user:pass@localhost:5432/db",
                "RATELIMIT_STORAGE_URI": "rediss://localhost:6379/0",
            }
        )

    with pytest.raises(RuntimeError, match="PostgreSQL"):
        create_app(
            {
                "TESTING": True,
                "ENVIRONMENT": "production",
                "SECRET_KEY": "x" * 48,
                "ARTIFACT_SIGNING_KEY": "s" * 48,
                "SESSION_COOKIE_SECURE": True,
                "CSRF_ENABLED": True,
                "DATABASE_URL": "sqlite:///:memory:",
                "RATELIMIT_STORAGE_URI": "rediss://localhost:6379/0",
            }
        )


def test_production_app_accepts_explicit_secure_configuration(tmp_path, monkeypatch):
    pytest.importorskip("flask")
    from bankpropensity import web
    from bankpropensity.web import create_app

    # This test verifies production configuration and the readiness route, not a
    # live PostgreSQL connection. With psycopg-pool installed, Database.__init__
    # eagerly opens a connection pool before the readiness methods can be mocked.
    # Inject a lightweight PostgreSQL-shaped test double so the test remains
    # deterministic and independent of local PostgreSQL/Redis services.
    class UnconnectedPostgresDatabase:
        def __init__(self, url, **_kwargs):
            self.url = url
            self.backend = "postgres"
            self.uses_postgres_pool = False

        def ping(self):
            return True

        def check_migrations_applied(self):
            return []

    monkeypatch.setattr(web, "_redis_ping", lambda _uri: True)
    monkeypatch.setattr(web, "Database", UnconnectedPostgresDatabase)
    postgres_ca = tmp_path / "postgres-ca.pem"
    redis_ca = tmp_path / "redis-ca.pem"
    postgres_ca.write_text("test CA placeholder", encoding="utf-8")
    redis_ca.write_text("test CA placeholder", encoding="utf-8")
    monkeypatch.setenv("BANKPROPENSITY_POSTGRES_CA_FILE", str(postgres_ca))
    monkeypatch.setenv("BANKPROPENSITY_REDIS_CA_FILE", str(redis_ca))
    database_url = "postgresql://user:pass@localhost:5432/db"
    app = create_app(
        {
            "TESTING": True,
            "ENVIRONMENT": "production",
            "SECRET_KEY": "x" * 48,
            "ARTIFACT_SIGNING_KEY": "s" * 48,
            "SESSION_COOKIE_SECURE": True,
            "CSRF_ENABLED": True,
            "DATA_ROOT": tmp_path,
            "WORKER_HEARTBEAT_FILE": tmp_path / ".worker-heartbeat",
            "DATABASE_URL": database_url,
            "RATELIMIT_STORAGE_URI": "rediss://localhost:6379/0",
            "AUTO_MIGRATE": False,
            "DATABASE_POOL_REQUIRED": False,
        }
    )
    assert app.config["SESSION_COOKIE_SECURE"] is True
    assert "sslmode=verify-full" in app.config["DATABASE_URL"]
    assert "sslrootcert=" in app.config["DATABASE_URL"]
    assert "ssl_cert_reqs=required" in app.config["RATELIMIT_STORAGE_URI"]
    assert "ssl_check_hostname=true" in app.config["RATELIMIT_STORAGE_URI"]
    assert "ssl_ca_certs=" in app.config["RATELIMIT_STORAGE_URI"]
    database = app.extensions["db"]
    assert "sslmode=verify-full" in database.url
    assert database.backend == "postgres"
    # Production readiness also requires a fresh worker heartbeat.
    heartbeat = tmp_path / ".worker-heartbeat"
    heartbeat.write_text("healthy", encoding="ascii")
    client = app.test_client()
    assert client.get("/health/ready").status_code == 200
    import os
    import time
    stale = time.time() - 120
    os.utime(heartbeat, (stale, stale))
    assert client.get("/health/ready").status_code == 503
    os.utime(heartbeat, None)
    heartbeat.unlink()
    assert client.get("/health/ready").status_code == 503


@pytest.mark.parametrize(
    ("database_url", "redis_url", "expected"),
    [
        (
            "postgresql://user:pass@db.example:5432/db",
            "rediss://cache.example:6379/0",
            "trusted CA",
        ),
        (
            "postgresql://user:pass@db.example:5432/db?sslmode=require",
            "rediss://cache.example:6379/0",
            "verify-full",
        ),
        ("postgresql://user:pass@db.example:5432/db", "redis://cache.example:6379/0", "rediss://"),
        (
            "postgresql://user:pass@db.example:5432/db",
            "rediss://cache.example:6379/0?ssl_cert_reqs=none",
            "certificate verification",
        ),
        (
            "postgresql://user:pass@db.example:5432/db",
            "rediss://cache.example:6379/0?ssl_check_hostname=false",
            "hostname",
        ),
    ],
)
def test_production_app_rejects_unverified_connection_settings(
    tmp_path, monkeypatch, database_url, redis_url, expected
):
    pytest.importorskip("flask")
    from bankpropensity.web import create_app

    ca_file = tmp_path / "trusted-ca.pem"
    ca_file.write_text("test CA placeholder", encoding="utf-8")
    monkeypatch.setenv("BANKPROPENSITY_POSTGRES_CA_FILE", str(ca_file))
    monkeypatch.setenv("BANKPROPENSITY_REDIS_CA_FILE", str(ca_file))
    if "trusted CA" in expected:
        monkeypatch.delenv("BANKPROPENSITY_POSTGRES_CA_FILE")
    with pytest.raises(RuntimeError, match=expected):
        create_app(
            {
                "TESTING": True,
                "ENVIRONMENT": "production",
                "SECRET_KEY": "x" * 48,
                "ARTIFACT_SIGNING_KEY": "s" * 48,
                "SESSION_COOKIE_SECURE": True,
                "CSRF_ENABLED": True,
                "DATABASE_URL": database_url,
                "RATELIMIT_STORAGE_URI": redis_url,
            }
        )


def test_production_app_rejects_missing_and_unreadable_ca(tmp_path, monkeypatch):
    pytest.importorskip("flask")
    from bankpropensity.web import create_app

    redis_ca = tmp_path / "redis-ca.pem"
    redis_ca.write_text("test CA placeholder", encoding="utf-8")
    monkeypatch.setenv("BANKPROPENSITY_REDIS_CA_FILE", str(redis_ca))
    monkeypatch.delenv("BANKPROPENSITY_POSTGRES_CA_FILE", raising=False)
    with pytest.raises(RuntimeError, match="trusted CA"):
        create_app(
            {
                "TESTING": True,
                "ENVIRONMENT": "production",
                "SECRET_KEY": "x" * 48,
                "ARTIFACT_SIGNING_KEY": "s" * 48,
                "SESSION_COOKIE_SECURE": True,
                "CSRF_ENABLED": True,
                "DATABASE_URL": "postgresql://user:pass@db.example:5432/db",
                "RATELIMIT_STORAGE_URI": "rediss://cache.example:6379/0",
            }
        )
    missing_ca = tmp_path / "missing-ca.pem"
    monkeypatch.setenv("BANKPROPENSITY_POSTGRES_CA_FILE", str(missing_ca))
    with pytest.raises(RuntimeError, match="missing or unreadable"):
        create_app(
            {
                "TESTING": True,
                "ENVIRONMENT": "production",
                "SECRET_KEY": "x" * 48,
                "ARTIFACT_SIGNING_KEY": "s" * 48,
                "SESSION_COOKIE_SECURE": True,
                "CSRF_ENABLED": True,
                "DATABASE_URL": "postgresql://user:pass@db.example:5432/db",
                "RATELIMIT_STORAGE_URI": "rediss://cache.example:6379/0",
            }
        )


def test_health_endpoints_report_readiness_and_server_request_id(tmp_path):
    pytest.importorskip("flask")
    from bankpropensity.web import create_app

    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret",
            "ARTIFACT_SIGNING_KEY": "s" * 48,
            "DATA_ROOT": tmp_path,
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        }
    )
    client = app.test_client()

    live = client.get("/health")
    assert live.status_code == 200
    assert len(live.headers["X-Request-ID"]) == 32

    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.get_json() == {"status": "ready"}
    assert "checks" not in ready.get_json()
    assert len(ready.headers["X-Request-ID"]) == 32
    # Confirm readiness probe did not leave or create temp files in DATA_ROOT.
    assert not list(tmp_path.glob(".readiness-*"))


def test_database_migration_backfills_and_clears_legacy_audit_ip(tmp_path):
    from bankpropensity.auth import create_organization
    from bankpropensity.db import Database

    database = Database(f"sqlite:///{(tmp_path / 'audit-ip.db').as_posix()}")
    database.apply_migrations()
    organization = create_organization(
        database, name="Audit IP Migration", slug="audit-ip-migration"
    )

    with database.transaction(org_id=organization["id"], immediate=True) as session:
        session.execute(
            "INSERT INTO audit_events "
            "(organization_id, actor_user_id, action, resource_type, resource_id, "
            "outcome, request_id, source_ip, details, created_at) "
            "VALUES (?, NULL, ?, ?, NULL, ?, NULL, ?, '{}', ?)",
            (
                organization["id"],
                "legacy.audit",
                "migration_test",
                "success",
                "192.0.2.99",
                "2026-01-01T00:00:00+00:00",
            ),
        )

    # Re-running migrations is idempotent and performs the one-time privacy backfill.
    database.apply_migrations()
    with database.transaction(org_id=organization["id"]) as session:
        row = session.fetchone(
            "SELECT source_ip, source_ip_hash FROM audit_events "
            "WHERE organization_id = ? AND action = ?",
            (organization["id"], "legacy.audit"),
        )
    assert row is not None
    assert row["source_ip"] is None
    assert row["source_ip_hash"] == hashlib.sha256(b"192.0.2.99").hexdigest()
    with database.transaction() as session:
        trigger = session.fetchone(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' "
            "AND name = 'audit_events_no_update'"
        )
    assert trigger is not None
