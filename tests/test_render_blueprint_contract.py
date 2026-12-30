"""Static release-contract tests for the separate Render production Blueprint."""

from __future__ import annotations

from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _load_yaml(path: str) -> dict[str, Any]:
    import yaml

    loaded = yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), f"{path} must contain a YAML mapping"
    return loaded


def _named_services(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    services = config.get("services")
    assert isinstance(services, list)
    result = {service["name"]: service for service in services}
    assert len(result) == len(services), "service names must be unique"
    return result


def _env(service: dict[str, Any]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for item in service.get("envVars", []):
        if isinstance(item, dict) and "key" in item:
            result[item["key"]] = item
    return result


def _assert_manual_secret(environment: dict[str, dict[str, Any]], name: str) -> None:
    assert name in environment, f"{name} must be declared on the service"
    assert environment[name].get("sync") is False, (
        f"{name} must be a dashboard-supplied secret, not a committed value"
    )
    assert "value" not in environment[name], (
        f"{name} must not contain a committed value"
    )


def test_public_demo_blueprint_remains_a_separate_free_web_service():
    config = _load_yaml("render.yaml")
    services = _named_services(config)

    assert set(services) == {"bankpropensity-ai-free"}
    demo = services["bankpropensity-ai-free"]
    assert demo["type"] == "web"
    assert demo["plan"] == "free"
    assert demo["branch"] == "main"
    assert demo["autoDeployTrigger"] == "checksPass"


def test_production_blueprint_starts_with_closed_network_allowlists():
    config = _load_yaml("render-production.yaml")

    assert config.get("previews", {}).get("generation") == "off"
    databases = config.get("databases")
    assert isinstance(databases, list) and len(databases) == 1

    database = databases[0]
    assert database["name"] == "bankpropensity-production-db"
    assert database["region"] == "singapore"
    assert database["plan"] != "free"
    assert database["ipAllowList"] == []

    services = _named_services(config)
    assert set(services) == {
        "bankpropensity-production-redis",
        "bankpropensity-production-web",
        "bankpropensity-production-drift-monitor",
        "bankpropensity-production-worker",
    }

    keyvalue = services["bankpropensity-production-redis"]
    assert keyvalue["type"] == "keyvalue"
    assert keyvalue["plan"] != "free"
    assert keyvalue["persistenceMode"] == "journal-snapshot"
    assert keyvalue["ipAllowList"] == []


def test_production_service_deploys_are_disabled_and_pinned_to_main():
    config = _load_yaml("render-production.yaml")
    services = _named_services(config)

    for name in (
        "bankpropensity-production-web",
        "bankpropensity-production-drift-monitor",
        "bankpropensity-production-worker",
    ):
        service = services[name]
        assert service["branch"] == "main"
        assert service["autoDeployTrigger"] == "off"
        assert service["region"] == "singapore"
        assert service["plan"] != "free"


def test_production_runtime_services_require_separate_manual_tls_and_storage_inputs():
    config = _load_yaml("render-production.yaml")
    services = _named_services(config)
    web = _env(services["bankpropensity-production-web"])
    worker = _env(services["bankpropensity-production-worker"])

    for env in (web, worker):
        assert env["BANKPROPENSITY_STORAGE_BACKEND"]["value"] == "s3"
        assert env["BANKPROPENSITY_S3_REGION"]["value"] == "ap-southeast-1"
        assert env["BANKPROPENSITY_S3_PREFIX"]["value"] == "bankpropensity-production"
        _assert_manual_secret(env, "BANKPROPENSITY_RATE_LIMIT_STORAGE_URI")
        _assert_manual_secret(env, "BANKPROPENSITY_S3_BUCKET")
        _assert_manual_secret(env, "BANKPROPENSITY_S3_KMS_KEY_ID")
        _assert_manual_secret(env, "AWS_ACCESS_KEY_ID")
        _assert_manual_secret(env, "AWS_SECRET_ACCESS_KEY")

    _assert_manual_secret(web, "BANKPROPENSITY_DATABASE_URL")
    _assert_manual_secret(worker, "BANKPROPENSITY_WORKER_DATABASE_URL")
    assert "BANKPROPENSITY_WORKER_DATABASE_URL" not in web
    assert "BANKPROPENSITY_DATABASE_URL" not in worker


def test_production_monitor_is_tenant_scoped_and_alert_delivery_is_explicit():
    config = _load_yaml("render-production.yaml")
    services = _named_services(config)
    monitor = services["bankpropensity-production-drift-monitor"]
    environment = _env(monitor)

    assert monitor["type"] == "cron"
    assert monitor["schedule"] == "0 */6 * * *"
    assert monitor["dockerCommand"] == "python scripts/run_scheduled_drift_monitor.py"
    for name in (
        "BANKPROPENSITY_ORG_ID",
        "BANKPROPENSITY_MONITOR_DATABASE_URL",
        "BANKPROPENSITY_ALERT_WEBHOOK_URL",
        "BANKPROPENSITY_ALERT_WEBHOOK_SECRET",
        "BANKPROPENSITY_S3_BUCKET",
        "BANKPROPENSITY_S3_KMS_KEY_ID",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
    ):
        _assert_manual_secret(environment, name)


def test_generated_shared_secrets_are_not_hardcoded():
    config = _load_yaml("render-production.yaml")
    groups = config.get("envVarGroups")
    assert isinstance(groups, list) and len(groups) == 1
    group = groups[0]
    assert group["name"] == "bankpropensity-production-shared-secrets"
    environment = {item["key"]: item for item in group["envVars"]}

    assert environment["BANKPROPENSITY_ENV"]["value"] == "production"
    for name in (
        "BANKPROPENSITY_SECRET_KEY",
        "BANKPROPENSITY_ARTIFACT_SIGNING_KEY",
        "BANKPROPENSITY_STORAGE_ENCRYPTION_KEY",
        "BANKPROPENSITY_METRICS_TOKEN",
    ):
        assert environment[name].get("generateValue") is True
        assert "value" not in environment[name]
