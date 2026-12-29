"""Tests for fail-closed PostgreSQL runtime role provisioning."""

from __future__ import annotations

# isort: skip_file
import pytest

from scripts.provision_postgres_runtime_roles import _load_roles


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
