"""Contract tests for the managed PostgreSQL migration profile."""

from __future__ import annotations

# isort: skip_file
import pytest
from pathlib import Path

from bankpropensity.db import (
    MANAGED_POSTGRES_MIGRATION_PROFILE,
    _should_defer_managed_postgres_migration,
)


@pytest.mark.parametrize(
    "version",
    [
        "0003_security_definer_role",
        "0007_web_worker_identity_privileges",
    ],
)
def test_managed_postgres_defers_only_superuser_only_legacy_migrations(version):
    assert _should_defer_managed_postgres_migration(
        "postgres",
        version,
        MANAGED_POSTGRES_MIGRATION_PROFILE,
    )


@pytest.mark.parametrize(
    "backend,version,profile",
    [
        ("sqlite", "0003_security_definer_role", MANAGED_POSTGRES_MIGRATION_PROFILE),
        ("postgres", "0001_tenant_security_schema", MANAGED_POSTGRES_MIGRATION_PROFILE),
        ("postgres", "0013_managed_postgres_function_roles", MANAGED_POSTGRES_MIGRATION_PROFILE),
        ("postgres", "0003_security_definer_role", ""),
    ],
)
def test_managed_profile_does_not_defer_other_migrations(backend, version, profile):
    assert not _should_defer_managed_postgres_migration(
        backend,
        version,
        profile,
    )


def test_unknown_managed_migration_profile_fails_closed():
    with pytest.raises(RuntimeError, match="Unknown BANKPROPENSITY_POSTGRES_MIGRATION_PROFILE"):
        _should_defer_managed_postgres_migration(
            "postgres",
            "0003_security_definer_role",
            "skip-everything",
        )


def test_managed_postgres_migration_asset_is_packaged_and_scoped():
    repository_root = Path(__file__).resolve().parents[1]
    root_migration = (
        repository_root
        / "migrations"
        / "postgres"
        / "0013_managed_postgres_function_roles.sql"
    )
    packaged_migration = (
        repository_root
        / "src"
        / "bankpropensity"
        / "migrations"
        / "postgres"
        / "0013_managed_postgres_function_roles.sql"
    )
    root_sql = root_migration.read_text(encoding="utf-8")
    packaged_sql = packaged_migration.read_text(encoding="utf-8")

    assert root_sql == packaged_sql
    assert "AS $bp$" in root_sql
    assert "NOBYPASSRLS" in root_sql
    assert "ALTER TABLE public.audit_events NO FORCE ROW LEVEL SECURITY" in root_sql
    assert "UPDATE public.audit_events" in root_sql
    assert "ALTER TABLE public.audit_events FORCE ROW LEVEL SECURITY" in root_sql
    assert "bankpropensity_backfill_legacy_audit_source_ip_hashes" not in root_sql
    assert "BYPASSRLS" not in root_sql.replace("NOBYPASSRLS", "")
