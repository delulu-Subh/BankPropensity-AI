"""Static release-contract checks for the documented single-node Compose topology."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any


class ComposeContractError(ValueError):
    """Raised when the resolved Compose config cannot satisfy runtime contracts."""


def _fail(message: str) -> None:
    raise ComposeContractError(message)


def _service_env(config: dict[str, Any], service_name: str) -> dict[str, str]:
    services = config.get("services")
    if not isinstance(services, dict):
        _fail("Compose config must contain a services object.")
    service = services.get(service_name)
    if not isinstance(service, dict):
        _fail(f"Compose service '{service_name}' is missing.")
    environment = service.get("environment")
    if not isinstance(environment, dict):
        _fail(f"Compose service '{service_name}' must expose an environment mapping.")
    return {str(key): str(value) for key, value in environment.items()}


def _absolute_instance_path(environment: dict[str, str], service_name: str) -> PurePosixPath:
    raw = environment.get("BANKPROPENSITY_INSTANCE", "")
    path = PurePosixPath(raw)
    if not raw or not path.is_absolute() or ".." in path.parts:
        _fail(
            f"Compose service '{service_name}' must use an absolute, traversal-free "
            "BANKPROPENSITY_INSTANCE path."
        )
    return path


def _artifact_volume_source(config: dict[str, Any], service_name: str, target: str) -> str:
    services = config["services"]
    mounts = services[service_name].get("volumes", [])
    if not isinstance(mounts, list):
        _fail(f"Compose service '{service_name}' volumes must be a list.")
    for mount in mounts:
        if (
            isinstance(mount, dict)
            and mount.get("target") == target
            and mount.get("type", "volume") == "volume"
        ):
            return str(mount.get("source", ""))
    _fail(f"Compose service '{service_name}' must mount a named volume at {target}.")


def _postgres_login_identity(dsn: str, service_name: str) -> str:
    """Extract the PostgreSQL role from a URI without exposing its password."""
    from urllib.parse import parse_qsl, unquote, urlsplit

    try:
        parsed = urlsplit(dsn)
        query_user_values = [
            value
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
            if key == "user"
        ]
    except ValueError:
        _fail(f"Compose service '{service_name}' has an invalid PostgreSQL URI DSN.")
    if parsed.scheme.lower() not in {"postgres", "postgresql"}:
        _fail(f"Compose service '{service_name}' must use a PostgreSQL URI DSN.")
    if len(query_user_values) > 1:
        _fail(
            f"Compose service '{service_name}' DSN must not specify the PostgreSQL user "
            "more than once."
        )

    # libpq applies URI query parameters after the authority. A user query
    # option overrides the authority username, so compare the effective role.
    username = query_user_values[0] if query_user_values else parsed.username
    if not username:
        _fail(f"Compose service '{service_name}' DSN must specify a PostgreSQL login role.")
    # parse_qsl already percent-decodes query values. Authority usernames still
    # need one decode from urlsplit, but decoding query values again changes roles.
    return username if query_user_values else unquote(username)


def validate_compose_contract(config: dict[str, Any]) -> None:
    """Validate secret parity, tenant DB separation and shared worker artifact/heartbeat paths.

    The function consumes resolved JSON output from Docker Compose, not raw YAML.
    Environment values are compared but never included in error messages.
    """
    web = _service_env(config, "web")
    worker = _service_env(config, "worker")

    required_shared_secrets = (
        "BANKPROPENSITY_ARTIFACT_SIGNING_KEY",
        "BANKPROPENSITY_STORAGE_ENCRYPTION_KEY",
    )
    for key in required_shared_secrets:
        web_value = web.get(key, "")
        worker_value = worker.get(key, "")
        if len(web_value) < 32 or len(worker_value) < 32:
            _fail(f"Both web and worker must receive a non-empty {key} of at least 32 characters.")
        if web_value != worker_value:
            _fail(f"Web and worker {key} values must be identical.")

    web_instance = _absolute_instance_path(web, "web")
    worker_instance = _absolute_instance_path(worker, "worker")
    if web_instance != worker_instance:
        _fail("Web and worker must use the same BANKPROPENSITY_INSTANCE path.")

    expected_heartbeat = web_instance / ".worker-heartbeat"
    web_heartbeat = web.get("BANKPROPENSITY_WORKER_HEARTBEAT_FILE", "")
    worker_heartbeat = worker.get("BANKPROPENSITY_WORKER_HEARTBEAT_FILE", "")
    if web_heartbeat != str(expected_heartbeat) or worker_heartbeat != str(expected_heartbeat):
        _fail(
            "Web and worker must use the same heartbeat file at "
            "<BANKPROPENSITY_INSTANCE>/.worker-heartbeat."
        )

    web_dsn = web.get("BANKPROPENSITY_DATABASE_URL", "").strip()
    worker_dsn = worker.get("BANKPROPENSITY_WORKER_DATABASE_URL", "").strip()
    if not web_dsn or not worker_dsn or web_dsn == worker_dsn:
        _fail("Web and worker must use separate non-empty PostgreSQL runtime DSNs.")
    web_role = _postgres_login_identity(web_dsn, "web")
    worker_role = _postgres_login_identity(worker_dsn, "worker")
    if web_role == worker_role:
        _fail("Web and worker must authenticate as distinct PostgreSQL login roles.")

    volume_target = str(web_instance)
    web_volume = _artifact_volume_source(config, "web", volume_target)
    worker_volume = _artifact_volume_source(config, "worker", volume_target)
    if not web_volume or web_volume != worker_volume:
        _fail(
            "Web and worker must mount the same named artifact volume "
            "at BANKPROPENSITY_INSTANCE."
        )
