"""Tests for fail-closed PostgreSQL runtime role provisioning."""

from __future__ import annotations

# isort: skip_file
import os

import pytest

from scripts.provision_postgres_runtime_roles import (
    _apply_migrations_with_profile,
    _load_roles,
    _migration_privilege_sufficient,
)


WEB_PASSWORD = "web-db-password-with-strong-entropy-0001"
WORKER_PASSWORD = "worker-db-password-with-strong-entropy-0002"


def test_runtime_role_passwords_map_to_separate_restricted_groups():
    web, worker = _load_roles(
        {
            "BANKPROPENSITY_WEB_DB_PASSWORD": WEB_PASSWORD,
            "BANKPROPENSITY_WORKER_DB_PASSWORD": WORKER_PASSWORD,
        }
    )

    assert web.login_name == "bankpropensity_web_login"
    assert web.group_name == "bankpropensity_web_runtime"
    assert web.password == WEB_PASSWORD
    assert worker.login_name == "bankpropensity_worker_login"
    assert worker.group_name == "bankpropensity_worker_runtime"
    assert worker.password == WORKER_PASSWORD


@pytest.mark.parametrize(
    "environment",
    [
        {},
        {"BANKPROPENSITY_WEB_DB_PASSWORD": WEB_PASSWORD},
        {"BANKPROPENSITY_WORKER_DB_PASSWORD": WORKER_PASSWORD},
        {
            "BANKPROPENSITY_WEB_DB_PASSWORD": "short",
            "BANKPROPENSITY_WORKER_DB_PASSWORD": WORKER_PASSWORD,
        },
        {
            "BANKPROPENSITY_WEB_DB_PASSWORD": WEB_PASSWORD,
            "BANKPROPENSITY_WORKER_DB_PASSWORD": "short",
        },
    ],
)
def test_runtime_role_passwords_require_two_strong_values(environment):
    with pytest.raises(ValueError, match="at least 32 characters"):
        _load_roles(environment)


def test_runtime_role_passwords_must_not_be_reused():
    with pytest.raises(ValueError, match="must be different"):
        _load_roles(
            {
                "BANKPROPENSITY_WEB_DB_PASSWORD": WEB_PASSWORD,
                "BANKPROPENSITY_WORKER_DB_PASSWORD": WEB_PASSWORD,
            }
        )


def test_optional_monitor_role_uses_a_distinct_least_privilege_group():
    monitor_password = "monitor-db-password-with-strong-entropy-0003"
    web, worker, monitor = _load_roles(
        {
            "BANKPROPENSITY_WEB_DB_PASSWORD": WEB_PASSWORD,
            "BANKPROPENSITY_WORKER_DB_PASSWORD": WORKER_PASSWORD,
            "BANKPROPENSITY_MONITOR_DB_PASSWORD": monitor_password,
        },
        include_monitor=True,
    )

    assert monitor.login_name == "bankpropensity_monitor_login"
    assert monitor.group_name == "bankpropensity_monitor_runtime"
    assert monitor.password == monitor_password
    assert len({web.password, worker.password, monitor.password}) == 3


def test_monitor_role_is_optional_for_existing_web_worker_provisioning():
    roles = _load_roles(
        {
            "BANKPROPENSITY_WEB_DB_PASSWORD": WEB_PASSWORD,
            "BANKPROPENSITY_WORKER_DB_PASSWORD": WORKER_PASSWORD,
        }
    )
    assert len(roles) == 2


def test_monitor_role_requires_a_distinct_strong_password():
    with pytest.raises(ValueError, match="MONITOR_DB_PASSWORD"):
        _load_roles(
            {
                "BANKPROPENSITY_WEB_DB_PASSWORD": WEB_PASSWORD,
                "BANKPROPENSITY_WORKER_DB_PASSWORD": WORKER_PASSWORD,
            },
            include_monitor=True,
        )
    with pytest.raises(ValueError, match="must be different"):
        _load_roles(
            {
                "BANKPROPENSITY_WEB_DB_PASSWORD": WEB_PASSWORD,
                "BANKPROPENSITY_WORKER_DB_PASSWORD": WORKER_PASSWORD,
                "BANKPROPENSITY_MONITOR_DB_PASSWORD": WEB_PASSWORD,
            },
            include_monitor=True,
        )


def test_managed_postgres_accepts_createrole_without_superuser():
    assert _migration_privilege_sufficient(
        is_superuser=False,
        can_create_role=True,
        managed_no_superuser=True,
    )
    assert not _migration_privilege_sufficient(
        is_superuser=False,
        can_create_role=False,
        managed_no_superuser=True,
    )


def test_self_hosted_profile_still_requires_superuser():
    assert _migration_privilege_sufficient(
        is_superuser=True,
        can_create_role=True,
        managed_no_superuser=False,
    )
    assert not _migration_privilege_sufficient(
        is_superuser=False,
        can_create_role=True,
        managed_no_superuser=False,
    )


def test_managed_migration_profile_is_applied_temporarily(monkeypatch):
    class FakeDatabase:
        def __init__(self):
            self.profile_seen = None

        def apply_migrations(self):
            self.profile_seen = os.environ.get(
                "BANKPROPENSITY_POSTGRES_MIGRATION_PROFILE"
            )
            return [{"version": "0013", "status": "applied"}]

    database = FakeDatabase()
    monkeypatch.delenv("BANKPROPENSITY_POSTGRES_MIGRATION_PROFILE", raising=False)
    result = _apply_migrations_with_profile(database, managed_no_superuser=True)

    assert result == [{"version": "0013", "status": "applied"}]
    assert database.profile_seen == "managed-no-superuser"
    assert "BANKPROPENSITY_POSTGRES_MIGRATION_PROFILE" not in os.environ


def test_existing_migration_profile_is_restored_after_apply(monkeypatch):
    import os

    class FakeDatabase:
        def apply_migrations(self):
            raise RuntimeError("simulated migration failure")

    monkeypatch.setenv("BANKPROPENSITY_POSTGRES_MIGRATION_PROFILE", "caller-profile")
    with pytest.raises(RuntimeError, match="simulated migration failure"):
        _apply_migrations_with_profile(
            FakeDatabase(),
            managed_no_superuser=True,
        )
    assert os.environ["BANKPROPENSITY_POSTGRES_MIGRATION_PROFILE"] == "caller-profile"
