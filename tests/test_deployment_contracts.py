"""Release-contract tests for the production Docker Compose topology."""

# isort: skip_file
from __future__ import annotations

import pytest

from bankpropensity.deployment_contracts import (
    ComposeContractError,
    validate_compose_contract,
)


INSTANCE = "/var/lib/bankpropensity"
HEARTBEAT = f"{INSTANCE}/.worker-heartbeat"
SIGNING_KEY = "compose-ci-signing-key-with-at-least-32-characters"
ENCRYPTION_KEY = "compose-ci-encryption-key-with-at-least-32-characters"


def compose_config():
    return {
        "services": {
            "web": {
                "environment": {
                    "BANKPROPENSITY_ENV": "production",
                    "BANKPROPENSITY_INSTANCE": INSTANCE,
                    "BANKPROPENSITY_WORKER_HEARTBEAT_FILE": HEARTBEAT,
                    "BANKPROPENSITY_ARTIFACT_SIGNING_KEY": SIGNING_KEY,
                    "BANKPROPENSITY_STORAGE_ENCRYPTION_KEY": ENCRYPTION_KEY,
                    "BANKPROPENSITY_DATABASE_URL": "postgresql://web-role@postgres/bankpropensity",
                },
                "volumes": [
                    {"type": "volume", "source": "bankpropensity_artifacts", "target": INSTANCE}
                ],
            },
            "worker": {
                "environment": {
                    "BANKPROPENSITY_ENV": "production",
                    "BANKPROPENSITY_INSTANCE": INSTANCE,
                    "BANKPROPENSITY_WORKER_HEARTBEAT_FILE": HEARTBEAT,
                    "BANKPROPENSITY_ARTIFACT_SIGNING_KEY": SIGNING_KEY,
                    "BANKPROPENSITY_STORAGE_ENCRYPTION_KEY": ENCRYPTION_KEY,
                    "BANKPROPENSITY_WORKER_DATABASE_URL": (
                        "postgresql://worker-role@postgres/bankpropensity"
                    ),
                },
                "volumes": [
                    {"type": "volume", "source": "bankpropensity_artifacts", "target": INSTANCE}
                ],
            },
        }
    }


def test_production_compose_contract_accepts_shared_secrets_roles_and_volume():
    validate_compose_contract(compose_config())


def test_production_compose_rejects_missing_storage_encryption_key():
    config = compose_config()
    del config["services"]["web"]["environment"]["BANKPROPENSITY_STORAGE_ENCRYPTION_KEY"]
    with pytest.raises(ComposeContractError, match="BANKPROPENSITY_STORAGE_ENCRYPTION_KEY"):
        validate_compose_contract(config)


def test_production_compose_rejects_different_worker_heartbeat_path():
    config = compose_config()
    config["services"]["worker"]["environment"]["BANKPROPENSITY_WORKER_HEARTBEAT_FILE"] = (
        "/tmp/bp-worker-heartbeat"
    )
    with pytest.raises(ComposeContractError, match="same heartbeat file"):
        validate_compose_contract(config)


def test_production_compose_rejects_shared_web_worker_database_login():
    config = compose_config()
    config["services"]["worker"]["environment"]["BANKPROPENSITY_WORKER_DATABASE_URL"] = (
        config["services"]["web"]["environment"]["BANKPROPENSITY_DATABASE_URL"]
    )
    with pytest.raises(ComposeContractError, match="separate non-empty"):
        validate_compose_contract(config)


def test_production_compose_rejects_non_shared_artifact_volume():
    config = compose_config()
    config["services"]["worker"]["volumes"][0]["source"] = "worker_private_artifacts"
    with pytest.raises(ComposeContractError, match="same named artifact volume"):
        validate_compose_contract(config)


def test_production_compose_rejects_short_or_non_shared_signing_keys():
    config = compose_config()
    config["services"]["web"]["environment"]["BANKPROPENSITY_ARTIFACT_SIGNING_KEY"] = "short"
    with pytest.raises(ComposeContractError, match="at least 32 characters"):
        validate_compose_contract(config)

def test_production_compose_rejects_same_postgres_role_with_different_dsn_options():
    config = compose_config()
    config["services"]["worker"]["environment"]["BANKPROPENSITY_WORKER_DATABASE_URL"] = (
        "postgresql://web-role:other-password@postgres:5432/bankpropensity?sslmode=verify-full"
    )
    with pytest.raises(ComposeContractError, match="distinct PostgreSQL login roles"):
        validate_compose_contract(config)


def test_production_compose_rejects_missing_postgres_login_role():
    config = compose_config()
    config["services"]["worker"]["environment"]["BANKPROPENSITY_WORKER_DATABASE_URL"] = (
        "postgresql://postgres.example.test:5432/bankpropensity"
    )
    with pytest.raises(ComposeContractError, match="specify a PostgreSQL login role"):
        validate_compose_contract(config)


def test_production_compose_allows_distinct_percent_encoded_postgres_roles():
    config = compose_config()
    config["services"]["worker"]["environment"]["BANKPROPENSITY_WORKER_DATABASE_URL"] = (
        "postgresql://worker%2Drole:password@postgres:5432/bankpropensity"
    )
    validate_compose_contract(config)


def test_production_compose_rejects_shared_effective_libpq_user_query_override():
    config = compose_config()
    config["services"]["web"]["environment"]["BANKPROPENSITY_DATABASE_URL"] = (
        "postgresql://web-role@postgres:5432/bankpropensity?user=shared-role"
    )
    config["services"]["worker"]["environment"]["BANKPROPENSITY_WORKER_DATABASE_URL"] = (
        "postgresql://worker-role@postgres:5432/bankpropensity?user=shared-role"
    )
    with pytest.raises(ComposeContractError, match="distinct PostgreSQL login roles"):
        validate_compose_contract(config)


def test_production_compose_accepts_distinct_effective_libpq_user_query_overrides():
    config = compose_config()
    config["services"]["web"]["environment"]["BANKPROPENSITY_DATABASE_URL"] = (
        "postgresql://authority-web@postgres:5432/bankpropensity?user=effective-web"
    )
    config["services"]["worker"]["environment"]["BANKPROPENSITY_WORKER_DATABASE_URL"] = (
        "postgresql://authority-worker@postgres:5432/bankpropensity?user=effective-worker"
    )
    validate_compose_contract(config)


def test_production_compose_decodes_effective_libpq_user_query_exactly_once():
    config = compose_config()
    config["services"]["web"]["environment"]["BANKPROPENSITY_DATABASE_URL"] = (
        "postgresql://authority-web@postgres:5432/bankpropensity"
        "?user=effective%252Frole"
    )
    config["services"]["worker"]["environment"]["BANKPROPENSITY_WORKER_DATABASE_URL"] = (
        "postgresql://authority-worker@postgres:5432/bankpropensity"
        "?user=effective%2Frole"
    )
    # libpq decodes each query value once: "%2F" and "/" are distinct role names.
    validate_compose_contract(config)


def test_production_compose_rejects_duplicate_libpq_user_query_parameters():
    config = compose_config()
    config["services"]["worker"]["environment"]["BANKPROPENSITY_WORKER_DATABASE_URL"] = (
        "postgresql://worker-role@postgres:5432/bankpropensity"
        "?user=worker-role&user=shared-role"
    )
    with pytest.raises(
        ComposeContractError,
        match="must not specify the PostgreSQL user more than once",
    ):
        validate_compose_contract(config)
