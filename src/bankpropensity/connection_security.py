"""Fail-closed TLS configuration for production service connections."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def _query_map(url: str) -> tuple[object, list[tuple[str, str]]]:
    parsed = urlsplit(url)
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    keys = [key.lower() for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise RuntimeError("Connection URL has duplicate security parameters.")
    return parsed, pairs


def _set_param(pairs: list[tuple[str, str]], key: str, value: str) -> None:
    for index, (existing, current) in enumerate(pairs):
        if existing.lower() == key.lower():
            if key.lower() in {"sslrootcert", "ssl_ca_certs"}:
                pairs[index] = (existing, value)
                return
            if current != value:
                raise RuntimeError(f"Connection URL has an unsafe {key} setting.")
            pairs[index] = (existing, value)
            return
    pairs.append((key, value))


def _validate_ca(path_value: str) -> str:
    path = Path(path_value).expanduser()
    if not path.is_file() or not os.access(path, os.R_OK):
        raise RuntimeError("Configured TLS CA file is missing or unreadable.")
    return str(path.resolve())


def secure_postgres_url(url: str, ca_file: str | None = None) -> str:
    """Require PostgreSQL certificate and hostname verification with a readable CA."""
    parsed, pairs = _query_map(url)
    if parsed.scheme.lower() not in {"postgres", "postgresql"} or not parsed.hostname:
        raise RuntimeError("Production PostgreSQL URL must identify a valid database host.")
    settings = {key.lower(): value for key, value in pairs}
    if settings.get("sslmode", "verify-full").lower() != "verify-full":
        raise RuntimeError("Production PostgreSQL requires sslmode=verify-full.")
    configured_ca = ca_file or settings.get("sslrootcert")
    if not configured_ca:
        raise RuntimeError("Production PostgreSQL requires a trusted CA file.")
    trusted_ca = _validate_ca(configured_ca)
    if settings.get("sslrootcert") and Path(settings["sslrootcert"]).resolve() != Path(trusted_ca):
        raise RuntimeError("PostgreSQL CA settings do not match.")
    _set_param(pairs, "sslmode", "verify-full")
    _set_param(pairs, "sslrootcert", trusted_ca)
    return urlunsplit(parsed._replace(query=urlencode(pairs)))


def secure_redis_url(url: str, ca_file: str | None = None) -> str:
    """Require Redis TLS, certificate validation, and hostname checking."""
    parsed, pairs = _query_map(url)
    if parsed.scheme.lower() != "rediss" or not parsed.hostname:
        raise RuntimeError("Production rate-limit storage requires a rediss:// host.")
    settings = {key.lower(): value for key, value in pairs}
    cert_reqs = settings.get("ssl_cert_reqs", "required").lower()
    hostname_check = settings.get("ssl_check_hostname", "true").lower()
    if cert_reqs != "required":
        raise RuntimeError("Production Redis TLS must require certificate verification.")
    if hostname_check not in {"true", "1"}:
        raise RuntimeError("Production Redis TLS must verify the server hostname.")
    configured_ca = ca_file or settings.get("ssl_ca_certs")
    if ca_file and settings.get("ssl_ca_certs"):
        if Path(settings["ssl_ca_certs"]).resolve() != Path(ca_file).expanduser().resolve():
            raise RuntimeError("Redis CA settings do not match.")
    if configured_ca:
        configured_ca = _validate_ca(configured_ca)
        _set_param(pairs, "ssl_ca_certs", configured_ca)
    _set_param(pairs, "ssl_cert_reqs", "required")
    _set_param(pairs, "ssl_check_hostname", "true")
    return urlunsplit(parsed._replace(query=urlencode(pairs)))
