"""Dependency-light regression tests for local key and migration bootstrapping."""

from __future__ import annotations

from pathlib import Path

import pytest

from bankpropensity.artifacts import (
    ArtifactIntegrityError,
    is_placeholder_secret,
    resolve_signing_key,
)
from bankpropensity.db import Database, DbSession, MigrationError, default_migrations_root
from bankpropensity.web import create_app
from bankpropensity.worker import build_worker_dependencies
from bankpropensity.worker_health import worker_heartbeat_is_fresh, write_worker_heartbeat


def test_development_signing_key_is_stable_across_process_initialization(tmp_path: Path) -> None:
    key_path = tmp_path / "instance" / ".artifact-signing-key"

    web_key = resolve_signing_key(None, environment="development", key_path=key_path)
    worker_key = resolve_signing_key(None, environment="development", key_path=key_path)

    assert len(web_key) >= 32
    assert worker_key == web_key
    assert key_path.read_text(encoding="utf-8").strip() == web_key


def test_development_signing_key_rejects_symlink(tmp_path: Path) -> None:
    target = tmp_path / "target.key"
    target.write_text("x" * 48, encoding="utf-8")
    link = tmp_path / "instance" / ".artifact-signing-key"
    link.parent.mkdir()
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is not available on this platform.")

    with pytest.raises(ArtifactIntegrityError):
        resolve_signing_key(None, environment="development", key_path=link)


def test_production_never_generates_a_local_fallback_key(tmp_path: Path) -> None:
    key_path = tmp_path / "instance" / ".artifact-signing-key"
    with pytest.raises(ArtifactIntegrityError):
        resolve_signing_key(None, environment="production", key_path=key_path)
    assert not key_path.exists()


def test_configured_migration_root_is_honored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    migration_root = tmp_path / "migrations"
    (migration_root / "sqlite").mkdir(parents=True)
    monkeypatch.setenv("BANKPROPENSITY_MIGRATIONS_DIR", str(migration_root))
    assert default_migrations_root() == migration_root.resolve()


def test_sqlite_migrations_apply_in_order_and_create_stale_job_index(tmp_path: Path) -> None:
    db_path = tmp_path / "bankpropensity.sqlite3"
    db = Database(f"sqlite:///{db_path.as_posix()}")

    results = db.apply_migrations()
    assert [item["version"] for item in results] == [
        "0001_initial",
        "0002_job_recovery",
        "0003_security_definer_role",
        "0004_session_revocation",
        "0005_export_lookup_index",
        "0006_worker_role_separation",
        "0007_model_run_deleting_status",
        "0008_audit_source_ip_hash",
        "0009_guest_last_activity",
        "0010_model_promotion",
    ]
    assert all(item["status"] == "applied" for item in results)

    with db.transaction() as session:
        versions = session.fetchall("SELECT version FROM schema_migrations ORDER BY version")
        indexes = session.fetchall(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND name = ?",
            ("jobs_stale_heartbeat_idx",),
        )
    assert [row["version"] for row in versions] == [
        "0001_initial",
        "0002_job_recovery",
        "0003_security_definer_role",
        "0004_session_revocation",
        "0005_export_lookup_index",
        "0006_worker_role_separation",
        "0007_model_run_deleting_status",
        "0008_audit_source_ip_hash",
        "0009_guest_last_activity",
        "0010_model_promotion",
    ]
    assert indexes == [{"name": "jobs_stale_heartbeat_idx"}]

    # Repeated migration runs must be idempotent and checksum-stable.
    second_run = db.apply_migrations()
    assert all(item["status"] == "already_applied" for item in second_run)


def test_sqlite_in_memory_database_persists_across_transactions() -> None:
    db = Database("sqlite:///:memory:")
    db.apply_migrations()

    with db.transaction() as session:
        versions = session.fetchall("SELECT version FROM schema_migrations ORDER BY version")

    assert [row["version"] for row in versions] == [
        "0001_initial",
        "0002_job_recovery",
        "0003_security_definer_role",
        "0004_session_revocation",
        "0005_export_lookup_index",
        "0006_worker_role_separation",
        "0007_model_run_deleting_status",
        "0008_audit_source_ip_hash",
        "0009_guest_last_activity",
        "0010_model_promotion",
    ]


def test_sample_secret_placeholders_are_rejected() -> None:
    assert is_placeholder_secret("replace-with-random-string-at-least-32-characters")
    assert is_placeholder_secret("CHANGE_ME_before_deploy")
    assert not is_placeholder_secret("a-realistic-random-secret-value-0123456789")


def test_artifact_signing_key_rejects_sample_placeholder() -> None:
    with pytest.raises(ArtifactIntegrityError, match="placeholder"):
        resolve_signing_key(
            "replace-with-separate-random-signing-key-32-plus-chars",
            environment="development",
        )


def test_db_session_normalizes_postgres_datetime_and_uuid_values():
    from datetime import datetime, timezone
    from uuid import UUID

    value = datetime(2026, 12, 26, 12, 30, tzinfo=timezone.utc)
    normalized = DbSession._plain(value)
    assert normalized == "2026-12-26T12:30:00+00:00"
    assert DbSession._plain(
        UUID("12345678123456781234567812345678")
    ) == "12345678-1234-5678-1234-567812345678"


def test_readiness_migration_check_fails_closed_when_root_is_missing(tmp_path: Path):
    db = Database(f"sqlite:///{(tmp_path / 'missing.sqlite3').as_posix()}")
    with pytest.raises(MigrationError, match="Migrations directory does not exist"):
        db.check_migrations_applied(tmp_path / "absent")


def test_session_version_migration_adds_revocation_counter(tmp_path: Path):
    db = Database(f"sqlite:///{(tmp_path / 'session-version.sqlite3').as_posix()}")
    db.apply_migrations()
    with db.transaction() as session:
        columns = session.fetchall("PRAGMA table_info(users)")
    version_column = next(column for column in columns if column["name"] == "session_version")
    assert str(version_column["dflt_value"]).strip("'\"") == "1"


def test_postgres_worker_role_migration_separates_global_queue_privileges():
    root = Path(__file__).resolve().parents[1]
    migration = (
        root / "migrations" / "postgres" / "0006_worker_role_separation.sql"
    ).read_text(encoding="utf-8")
    normalized = " ".join(migration.lower().split())

    assert "create role bankpropensity_worker_runtime" in normalized
    assert "grant bankpropensity_runtime to bankpropensity_worker_runtime" in normalized
    assert (
        "revoke all on function "
        "claim_next_queued_job(text) from bankpropensity_runtime"
    ) in normalized
    assert (
        "grant execute on function "
        "claim_next_queued_job(text) to bankpropensity_worker_runtime"
    ) in normalized
    assert (
        "revoke all on function "
        "reclaim_stale_jobs(integer) from bankpropensity_runtime"
    ) in normalized
    assert (
        "grant execute on function "
        "reclaim_stale_jobs(integer) to bankpropensity_worker_runtime"
    ) in normalized
    assert (
        "purge_expired_idempotency_keys(integer) to bankpropensity_worker_runtime"
    ) not in normalized
    assert "bypassrls" in normalized


def test_packager_rejects_sensitive_names_and_private_key_suffixes():
    from scripts.package_source import SENSITIVE_NAME_RE, SENSITIVE_SUFFIXES

    assert SENSITIVE_NAME_RE.search(".env.production")
    assert SENSITIVE_NAME_RE.search("service-credentials.json")
    assert SENSITIVE_NAME_RE.search("private_key_backup.txt")
    assert ".pem" in SENSITIVE_SUFFIXES
    assert ".p12" in SENSITIVE_SUFFIXES
    assert SENSITIVE_NAME_RE.search(".env.example")


def test_postgres_web_worker_identity_privileges_are_separated():
    root = Path(__file__).resolve().parents[1]
    migration = (
        root
        / "migrations"
        / "postgres"
        / "0007_web_worker_identity_privileges.sql"
    ).read_text(encoding="utf-8")
    normalized = " ".join(migration.lower().split())

    assert "create role bankpropensity_web_runtime" in normalized
    assert "grant bankpropensity_runtime to bankpropensity_web_runtime" in normalized
    assert (
        "revoke select on organizations, memberships, users "
        "from bankpropensity_runtime"
    ) in normalized
    assert (
        "revoke all on function lookup_user_for_login(citext) "
        "from bankpropensity_runtime"
    ) in normalized
    assert (
        "grant execute on function lookup_user_for_login(citext) "
        "to bankpropensity_web_runtime"
    ) in normalized
    assert (
        "grant select (id, email, display_name, is_active, "
        "password_changed_at, session_version)"
    ) in normalized
    assert (
        "grant update (last_login_at, session_version) "
        "on users to bankpropensity_web_runtime"
    ) in normalized



@pytest.mark.parametrize(
    "encryption_key",
    [
        None,
        "replace-with-random-string-at-least-32-characters",
    ],
)
def test_public_guest_app_refuses_missing_or_placeholder_storage_key(
    tmp_path: Path, encryption_key: str | None
) -> None:
    config = {
        "ENVIRONMENT": "demo",
        "TESTING": False,
        "GUEST_ACCESS_ENABLED": True,
        "SECRET_KEY": "public-demo-session-secret-value-0123456789",
        "ARTIFACT_SIGNING_KEY": "public-demo-signing-secret-value-0123456789",
        "STORAGE_ENCRYPTION_KEY": encryption_key,
        "DATA_ROOT": tmp_path,
        "DATABASE_URL": f"sqlite:///{(tmp_path / 'guest-key.db').as_posix()}",
    }
    with pytest.raises(RuntimeError, match="BANKPROPENSITY_STORAGE_ENCRYPTION_KEY"):
        create_app(config)


@pytest.mark.parametrize(
    "encryption_key",
    [
        None,
        "CHANGE_ME_storage_encryption_key_with_length",
    ],
)
def test_public_demo_worker_refuses_missing_or_placeholder_storage_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    encryption_key: str | None,
) -> None:
    monkeypatch.setenv("BANKPROPENSITY_ENV", "demo")
    monkeypatch.setenv("BANKPROPENSITY_INSTANCE", str(tmp_path))
    monkeypatch.setenv(
        "BANKPROPENSITY_ARTIFACT_SIGNING_KEY",
        "public-demo-signing-secret-value-0123456789",
    )
    if encryption_key is None:
        monkeypatch.delenv("BANKPROPENSITY_STORAGE_ENCRYPTION_KEY", raising=False)
    else:
        monkeypatch.setenv("BANKPROPENSITY_STORAGE_ENCRYPTION_KEY", encryption_key)

    with pytest.raises(RuntimeError, match="BANKPROPENSITY_STORAGE_ENCRYPTION_KEY"):
        build_worker_dependencies()


def test_worker_heartbeat_freshness_and_readiness_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import os
    import time

    heartbeat = tmp_path / "worker-heartbeat"
    monkeypatch.setenv("BANKPROPENSITY_WORKER_HEARTBEAT_FILE", str(heartbeat))
    assert not worker_heartbeat_is_fresh(max_age_seconds=90)

    write_worker_heartbeat()
    assert worker_heartbeat_is_fresh(max_age_seconds=90)

    old = time.time() - 120
    os.utime(heartbeat, (old, old))
    assert not worker_heartbeat_is_fresh(max_age_seconds=90)

    readiness_root = tmp_path / "readiness"
    readiness_root.mkdir()
    app = create_app(
        {
            "TESTING": True,
            "ENVIRONMENT": "development",
            "REQUIRE_WORKER_HEARTBEAT": True,
            "SECRET_KEY": "readiness-test-secret-key-with-at-least-32-bytes",
            "ARTIFACT_SIGNING_KEY": "readiness-test-signing-key-with-at-least-32-bytes",
            "DATA_ROOT": readiness_root,
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'readiness.db').as_posix()}",
            "AUTO_MIGRATE": True,
        }
    )
    client = app.test_client()
    response = client.get("/health/ready")
    assert response.status_code == 503

    write_worker_heartbeat()
    ready = client.get("/health/ready")
    assert ready.status_code == 200
